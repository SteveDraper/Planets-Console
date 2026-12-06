import { describe, expect, it } from 'vitest'
import pinnedKinds from './evidenceGapKinds.fixture.json'
import { EVIDENCE_GAP_KINDS, evidenceGapsSchema } from './evidenceGapSchema'

describe('evidence gap kinds', () => {
  it('match the list the BFF parity test pins against Core', () => {
    expect([...EVIDENCE_GAP_KINDS]).toEqual(pinnedKinds)
  })

  it('reject an unknown kind', () => {
    expect(evidenceGapsSchema.safeParse(['prior_fleet_incomplete']).success).toBe(true)
    expect(evidenceGapsSchema.safeParse(['not_a_gap']).success).toBe(false)
  })
})
