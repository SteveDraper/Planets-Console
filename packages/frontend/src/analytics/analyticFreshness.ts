/**
 * Freshness shared by fleet and scoreboard rows.
 *
 * The backend paints what a stored artefact lacks (`gaps`; null while nothing
 * is stored). The row's run phase says whether work in flight may still replace
 * it. Together they pick the label: no label is complete evidence, Provisional
 * is missing evidence while the run is open, Partial is missing evidence with
 * nothing in flight, and Turn load is only before any result has been shown.
 */

import type { EvidenceGapKind } from '../api/evidenceGapSchema'

export type AnalyticFreshness = 'turn-load' | 'provisional' | 'partial' | 'none'

/**
 * Where the row's run is. `connecting` is the seed before any admission signal
 * and counts as open; `admitted` follows an admission paint; `accepted` is
 * work accepted for the row; `settled` is its terminal.
 */
export type AnalyticRunPhase = 'connecting' | 'admitted' | 'accepted' | 'settled'

export type FreshnessState = {
  /** The stored artefact's gaps, or null when nothing is stored. */
  gaps: readonly EvidenceGapKind[] | null
  runPhase: AnalyticRunPhase
  /** A computed result was shown since this connection began. */
  hasShownResult: boolean
}

export function initialFreshnessState(): FreshnessState {
  return { gaps: null, runPhase: 'connecting', hasShownResult: false }
}

/** An admission paint of a stored artefact, with its gaps. */
export function freshnessAfterStoredPaint(gaps: readonly EvidenceGapKind[]): FreshnessState {
  return { gaps, runPhase: 'admitted', hasShownResult: true }
}

/** An admission signal with nothing stored. A result shown earlier stays shown. */
export function freshnessAfterAbsentPaint(state: FreshnessState): FreshnessState {
  return { ...state, gaps: null, runPhase: 'admitted' }
}

/**
 * Run activity opens the row: work accepted, progress, or a held result.
 * Accepted work and a held result show a result; progress alone does not.
 */
export function freshnessAfterRunActivity(
  state: FreshnessState,
  { showsResult }: { showsResult: boolean }
): FreshnessState {
  return {
    ...state,
    runPhase: 'accepted',
    hasShownResult: state.hasShownResult || showsResult,
  }
}

/** A host-turn save paints its artefact's gaps; the run phase is unchanged. */
export function freshnessAfterSave(
  state: FreshnessState,
  gaps: readonly EvidenceGapKind[]
): FreshnessState {
  return { ...state, gaps, hasShownResult: true }
}

/**
 * The row's terminal. `gaps` replaces the stored gaps when the terminal paints
 * a stored artefact; otherwise they are unchanged.
 */
export function freshnessAfterSettle(
  state: FreshnessState,
  { gaps, showsResult }: { gaps?: readonly EvidenceGapKind[]; showsResult: boolean }
): FreshnessState {
  return {
    gaps: gaps ?? state.gaps,
    runPhase: 'settled',
    hasShownResult: state.hasShownResult || showsResult,
  }
}

export function freshnessLabel(state: FreshnessState): AnalyticFreshness {
  if (state.runPhase === 'connecting') {
    return 'none'
  }
  if (state.gaps == null) {
    return state.runPhase === 'admitted' && !state.hasShownResult ? 'turn-load' : 'none'
  }
  if (state.gaps.length === 0) {
    return 'none'
  }
  return state.runPhase === 'settled' ? 'partial' : 'provisional'
}

/** A labelled row's word and the gaps its hover explains. */
export type FreshnessDisplay = {
  label: Exclude<AnalyticFreshness, 'none'>
  gaps: readonly EvidenceGapKind[]
}

/** What a row shows, or null when it has no label. */
export function freshnessDisplay(state: FreshnessState): FreshnessDisplay | null {
  const label = freshnessLabel(state)
  if (label === 'none') {
    return null
  }
  return { label, gaps: state.gaps ?? [] }
}
