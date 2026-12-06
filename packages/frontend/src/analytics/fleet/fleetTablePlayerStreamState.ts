import type { FleetTableStreamEvent } from '../../api/fleetTableStreamEventSchema'
import {
  freshnessAfterAbsentPaint,
  freshnessAfterRunActivity,
  freshnessAfterSave,
  freshnessAfterSettle,
  freshnessAfterStoredPaint,
  freshnessDisplay,
  initialFreshnessState,
  type FreshnessDisplay,
  type FreshnessState,
} from '../analyticFreshness'
import type { FleetCountDiscrepancy, FleetTablePlayer, FleetTableRecord } from './fleetTableWireSchema'

export const FLEET_MATERIALIZATION_PENDING_SUMMARY = 'Fleet materialization in progress'

export type FleetDiscrepancyOverlay = 'inherit' | 'set' | 'clear'

/** Painted roster: this turn's sightings, or a stored ledger. */
export type FleetRosterPaint = 'sightings' | 'ledger'

/**
 * Map picture for one player. A stored ledger is the paint, including an
 * approximate fleet and a Provisional ledger. Sightings are the paint
 * only while this turn has no ledger. A host-turn ledger save replaces it.
 * Stream updates that do not save a ledger leave this picture in place.
 */
export type FleetMapPaint = {
  source: FleetRosterPaint
  playerName: string
  records: readonly FleetTableRecord[]
}

export type FleetPlayerStreamSlice = {
  playerName?: string
  records?: readonly FleetTableRecord[]
  rosterPaint?: FleetRosterPaint
  mapPaint?: FleetMapPaint
  discrepancyOverlay: FleetDiscrepancyOverlay
  discrepancy?: FleetCountDiscrepancy
  isComplete: boolean
  isFinal: boolean
  ledgerWriting: boolean
  /** The row's label and the gaps its hover explains; null when it has no label. */
  freshness: FreshnessDisplay | null
  summary: string
  error: string | null
}

export type FleetPlayerStreamState = {
  playerName: string | null
  records: FleetTableRecord[] | null
  rosterPaint: FleetRosterPaint | null
  mapPaint: FleetMapPaint | null
  discrepancyOverlay: FleetDiscrepancyOverlay
  discrepancy?: FleetCountDiscrepancy
  /** Display only: the shown ledger is finished. The run phase in `freshness` decides reconnects. */
  isComplete: boolean
  isFinal: boolean
  ledgerWriting: boolean
  /** Stored gaps and the row's run phase. */
  freshness: FreshnessState
  summary: string
  error: string | null
}

/** The player's run has reached its terminal (a complete or an error). */
export function isFleetPlayerStreamSettled(state: FleetPlayerStreamState): boolean {
  return state.freshness.runPhase === 'settled'
}

export function initialFleetPlayerStreamState(): FleetPlayerStreamState {
  return {
    playerName: null,
    records: null,
    rosterPaint: null,
    mapPaint: null,
    discrepancyOverlay: 'inherit',
    isComplete: false,
    isFinal: false,
    ledgerWriting: false,
    freshness: initialFreshnessState(),
    summary: '',
    error: null,
  }
}

/** Connection seed. No label until an admission paint arrives. */
export function pendingFleetPlayerStreamSlice(): FleetPlayerStreamSlice {
  return {
    discrepancyOverlay: 'inherit',
    isComplete: false,
    isFinal: false,
    ledgerWriting: false,
    freshness: null,
    summary: '',
    error: null,
  }
}

function upsertRecord(
  records: FleetTableRecord[],
  record: FleetTableRecord
): FleetTableRecord[] {
  const index = records.findIndex((entry) => entry.recordId === record.recordId)
  if (index < 0) {
    return [...records, record]
  }
  const next = [...records]
  next[index] = record
  return next
}

function ledgerDisplayState(
  ledger: FleetTablePlayer
): Pick<FleetPlayerStreamState, 'playerName' | 'records' | 'discrepancyOverlay' | 'discrepancy'> {
  const hasDiscrepancy = ledger.discrepancy != null
  return {
    playerName: ledger.playerName,
    records: [...ledger.records],
    discrepancyOverlay: hasDiscrepancy ? 'set' : 'clear',
    discrepancy: ledger.discrepancy,
  }
}

function mapPaintFromLedger(
  source: FleetRosterPaint,
  ledger: FleetTablePlayer
): FleetMapPaint {
  return {
    source,
    playerName: ledger.playerName,
    records: [...ledger.records],
  }
}

function provenanceSummary(event: Extract<FleetTableStreamEvent, { type: 'provenance' }>): string {
  if (!event.turnEvidenceAtN) {
    return 'Collecting turn evidence'
  }
  if (!event.priorLedgerAtNMinus1) {
    return 'Building prior ledger'
  }
  if (!event.isFinal) {
    return 'Refining fleet records'
  }
  return 'Finalizing fleet ledger'
}

export function reduceFleetPlayerStreamState(
  state: FleetPlayerStreamState,
  event: FleetTableStreamEvent
): FleetPlayerStreamState {
  if (event.type === 'roster_paint') {
    const freshness =
      event.paint === 'ledger'
        ? freshnessAfterStoredPaint(event.evidenceGaps)
        : freshnessAfterAbsentPaint(state.freshness)
    return {
      ...state,
      ...ledgerDisplayState(event.ledger),
      freshness,
      isComplete: false,
      rosterPaint: event.paint,
      mapPaint: mapPaintFromLedger(event.paint, event.ledger),
      ledgerWriting: false,
      error: null,
    }
  }

  if (event.type === 'work_accepted') {
    return {
      ...state,
      freshness: freshnessAfterRunActivity(state.freshness, { showsResult: true }),
      isComplete: false,
      ledgerWriting: false,
    }
  }

  if (event.type === 'ledger_write') {
    return {
      ...state,
      ledgerWriting: event.writing,
      summary: event.writing ? FLEET_MATERIALIZATION_PENDING_SUMMARY : state.summary,
    }
  }

  if (event.type === 'ledger_updated') {
    const summary = state.isComplete ? state.summary : 'Refining fleet records'
    // Hold the painted roster. An unpainted stream still shows this ledger.
    // Map paint changes only when this event saves the host-turn ledger.
    if (!event.replacesTurnLoad) {
      if (state.rosterPaint != null) {
        return { ...state, summary }
      }
      return {
        ...state,
        ...ledgerDisplayState(event.ledger),
        summary,
        rosterPaint: null,
        error: null,
      }
    }
    return {
      ...state,
      ...ledgerDisplayState(event.ledger),
      summary,
      freshness: freshnessAfterSave(state.freshness, event.evidenceGaps),
      rosterPaint: null,
      ledgerWriting: false,
      mapPaint: mapPaintFromLedger('ledger', event.ledger),
      error: null,
    }
  }

  if (event.type === 'record_refined') {
    // A painted roster stays until a replacing ledger writes records.
    if (state.rosterPaint != null) {
      return state
    }
    const baseRecords = state.records ?? []
    return {
      ...state,
      records: upsertRecord(baseRecords, event.record),
      error: null,
    }
  }

  if (event.type === 'provenance') {
    return {
      ...state,
      isFinal: event.isFinal,
      summary: state.isComplete ? state.summary : provenanceSummary(event),
    }
  }

  if (event.type === 'complete') {
    return {
      ...state,
      freshness: freshnessAfterSettle(state.freshness, { showsResult: false }),
      isComplete: true,
      isFinal: event.isFinal,
      ledgerWriting: false,
      summary: event.summary,
      error: null,
    }
  }

  if (event.type === 'error') {
    return {
      ...state,
      freshness: freshnessAfterSettle(state.freshness, { showsResult: false }),
      isComplete: true,
      ledgerWriting: false,
      error: event.detail,
      summary: event.detail,
    }
  }

  return state
}

export function fleetPlayerStreamSliceFromState(
  state: FleetPlayerStreamState
): FleetPlayerStreamSlice | null {
  const hasProgressMetadata =
    state.summary !== FLEET_MATERIALIZATION_PENDING_SUMMARY || state.isFinal
  const freshness = freshnessDisplay(state.freshness)

  if (
    !state.ledgerWriting &&
    state.records == null &&
    state.playerName == null &&
    state.discrepancyOverlay === 'inherit' &&
    state.error == null &&
    !state.isComplete &&
    !hasProgressMetadata &&
    freshness == null
  ) {
    return null
  }

  const slice: FleetPlayerStreamSlice = {
    discrepancyOverlay: state.discrepancyOverlay,
    isComplete: state.isComplete,
    isFinal: state.isFinal,
    ledgerWriting: state.ledgerWriting,
    freshness,
    summary: state.summary,
    error: state.error,
  }

  if (state.playerName != null) {
    slice.playerName = state.playerName
  }
  if (state.records != null) {
    slice.records = state.records
  }
  if (state.rosterPaint != null) {
    slice.rosterPaint = state.rosterPaint
  }
  if (state.mapPaint != null) {
    slice.mapPaint = state.mapPaint
  }
  if (state.discrepancyOverlay === 'set' && state.discrepancy != null) {
    slice.discrepancy = state.discrepancy
  }

  return slice
}

function resolveFleetDiscrepancy(
  streamSlice: FleetPlayerStreamSlice | undefined
): FleetCountDiscrepancy | undefined {
  switch (streamSlice?.discrepancyOverlay) {
    case 'set':
      return streamSlice.discrepancy
    case 'clear':
      return undefined
    default:
      return undefined
  }
}

export function fleetPlayerFromStreamSlice(
  streamSlice: FleetPlayerStreamSlice | undefined,
  fallbackPlayerName: string
): {
  playerName: string
  records: readonly FleetTableRecord[]
  discrepancy?: FleetCountDiscrepancy
  streamError: string | null
  streamSlice: FleetPlayerStreamSlice | undefined
} {
  const playerName = streamSlice?.playerName ?? fallbackPlayerName
  const records = streamSlice?.records ?? []
  const discrepancy = resolveFleetDiscrepancy(streamSlice)

  return {
    playerName,
    records,
    ...(discrepancy != null ? { discrepancy } : {}),
    streamError: streamSlice?.error ?? null,
    streamSlice,
  }
}
