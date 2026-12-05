/**
 * Evidence a stored fleet ledger or scoreboard row lacks: the Core `EvidenceGapKind` values.
 * A parity test pins this list to `evidenceGapKinds.fixture.json`, which the BFF test also reads.
 */

import { z } from 'zod'

export const EVIDENCE_GAP_KINDS = [
  'fleet_history_behind_mark',
  'this_turn_scoreboard',
  'prior_fleet_incomplete',
] as const

export const evidenceGapKindSchema = z.enum(EVIDENCE_GAP_KINDS)

/** A stored artefact's gaps; an empty list means its evidence is complete. */
export const evidenceGapsSchema = z.array(evidenceGapKindSchema)

export type EvidenceGapKind = z.infer<typeof evidenceGapKindSchema>
