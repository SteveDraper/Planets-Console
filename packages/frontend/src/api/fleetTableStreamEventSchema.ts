/**
 * Fleet table NDJSON stream: runtime validation and TypeScript types.
 */

import { z } from 'zod'
import { evidenceGapsSchema, type EvidenceGapKind } from './evidenceGapSchema'
import {
  fleetTablePlayerSchema,
  fleetTableRecordSchema,
} from '../analytics/fleet/fleetTableWireSchema'

const fleetTableStreamPlayerScopeSchema = z.object({
  playerId: z.number().int().optional(),
})

/** `evidenceGaps` is present exactly when `replacesTurnLoad` (the event schema enforces it). */
export const fleetTableStreamLedgerUpdatedEventSchema =
  fleetTableStreamPlayerScopeSchema.extend({
    type: z.literal('ledger_updated'),
    ledger: fleetTablePlayerSchema,
    replacesTurnLoad: z.boolean(),
    evidenceGaps: evidenceGapsSchema.optional(),
  })

/** `evidenceGaps` is present exactly on a `ledger` paint (the event schema enforces it). */
export const fleetTableStreamRosterPaintEventSchema =
  fleetTableStreamPlayerScopeSchema.extend({
    type: z.literal('roster_paint'),
    paint: z.enum(['sightings', 'ledger']),
    ledger: fleetTablePlayerSchema,
    evidenceGaps: evidenceGapsSchema.optional(),
  })

export const fleetTableStreamRecordRefinedEventSchema =
  fleetTableStreamPlayerScopeSchema.extend({
    type: z.literal('record_refined'),
    record: fleetTableRecordSchema,
  })

export const fleetTableStreamProvenanceEventSchema =
  fleetTableStreamPlayerScopeSchema.extend({
    type: z.literal('provenance'),
    turnEvidenceAtN: z.boolean(),
    priorLedgerAtNMinus1: z.boolean(),
    isFinal: z.boolean(),
  })

export const fleetTableStreamCompleteEventSchema = fleetTableStreamPlayerScopeSchema.extend({
  type: z.literal('complete'),
  isFinal: z.boolean(),
  summary: z.string(),
})

export const fleetTableStreamErrorEventSchema = fleetTableStreamPlayerScopeSchema.extend({
  type: z.literal('error'),
  detail: z.string(),
})

export const fleetTableStreamWorkAcceptedEventSchema =
  fleetTableStreamPlayerScopeSchema.extend({
    type: z.literal('work_accepted'),
  })

export const fleetTableStreamLedgerWriteEventSchema =
  fleetTableStreamPlayerScopeSchema.extend({
    type: z.literal('ledger_write'),
    writing: z.boolean(),
  })

const fleetTableStreamEventUnionSchema = z.discriminatedUnion('type', [
  fleetTableStreamLedgerUpdatedEventSchema,
  fleetTableStreamRosterPaintEventSchema,
  fleetTableStreamRecordRefinedEventSchema,
  fleetTableStreamProvenanceEventSchema,
  fleetTableStreamCompleteEventSchema,
  fleetTableStreamErrorEventSchema,
  fleetTableStreamWorkAcceptedEventSchema,
  fleetTableStreamLedgerWriteEventSchema,
])

type FleetTableStreamEventShape = z.infer<typeof fleetTableStreamEventUnionSchema>
type LedgerUpdatedShape = Extract<FleetTableStreamEventShape, { type: 'ledger_updated' }>
type RosterPaintShape = Extract<FleetTableStreamEventShape, { type: 'roster_paint' }>
type WithGaps = { evidenceGaps: EvidenceGapKind[] }
type WithoutGaps = { evidenceGaps?: undefined }

/** A stream event, with `evidenceGaps` present exactly where a stored ledger is painted. */
export type FleetTableStreamEvent =
  | Exclude<FleetTableStreamEventShape, { type: 'ledger_updated' | 'roster_paint' }>
  | (LedgerUpdatedShape & { replacesTurnLoad: true } & WithGaps)
  | (LedgerUpdatedShape & { replacesTurnLoad: false } & WithoutGaps)
  | (RosterPaintShape & { paint: 'ledger' } & WithGaps)
  | (RosterPaintShape & { paint: 'sightings' } & WithoutGaps)

/** Whether this event paints a stored ledger, and so must carry its gaps; null when gaps never apply. */
function paintsStoredLedger(event: FleetTableStreamEventShape): boolean | null {
  if (event.type === 'ledger_updated') {
    return event.replacesTurnLoad
  }
  if (event.type === 'roster_paint') {
    return event.paint === 'ledger'
  }
  return null
}

export const fleetTableStreamEventSchema = fleetTableStreamEventUnionSchema.superRefine(
  (event, ctx): event is FleetTableStreamEvent => {
    const requiresGaps = paintsStoredLedger(event)
    if (requiresGaps == null) {
      return true
    }
    const hasGaps = 'evidenceGaps' in event && event.evidenceGaps != null
    if (hasGaps === requiresGaps) {
      return true
    }
    ctx.addIssue({
      code: z.ZodIssueCode.custom,
      path: ['evidenceGaps'],
      message: requiresGaps
        ? 'A stored ledger paint must carry evidenceGaps.'
        : 'Only a stored ledger paint carries evidenceGaps.',
    })
    return false
  }
)

export function formatFleetTableStreamValidationError(error: z.ZodError): string {
  const issue = error.issues[0]
  if (!issue) {
    return 'Fleet table stream event has an invalid shape.'
  }
  if (issue.code === 'invalid_union_discriminator') {
    return 'Fleet table stream returned unknown event type.'
  }
  if (issue.path.includes('detail')) {
    return 'Fleet table stream error event has an invalid shape.'
  }
  return 'Fleet table stream event has an invalid shape.'
}
