import { describe, expect, it } from 'vitest'
import { perspectiveRow } from '../../lib/perspectiveRowTestFixtures'
import { playerNamesFrom } from '../../lib/playerNames'
import {
  formatHomeworldCandidateConfidenceLabel,
  formatHomeworldCandidateOwnerSlotLabel,
} from './formatHomeworldCandidateLabels'
import type { HomeworldCandidateRecord } from './wireSchema'

function candidate(
  overrides: Partial<HomeworldCandidateRecord> = {}
): HomeworldCandidateRecord {
  return {
    planetId: overrides.planetId ?? 1,
    perspective: 'perspective' in overrides ? overrides.perspective! : 1,
    confidenceTier: overrides.confidenceTier ?? 'definite',
    attribution: overrides.attribution ?? 'inferred',
    assertedCue: overrides.assertedCue ?? false,
    locationAsserted: overrides.locationAsserted ?? false,
    isMostProbable: overrides.isMostProbable ?? false,
  }
}

describe('formatHomeworldCandidateConfidenceLabel', () => {
  it('uses Title Case by default and folds asserted into table labels', () => {
    expect(formatHomeworldCandidateConfidenceLabel(candidate())).toBe('Definite')
    expect(
      formatHomeworldCandidateConfidenceLabel(
        candidate({ confidenceTier: 'possible', isMostProbable: true })
      )
    ).toBe('Possible (most probable)')
    expect(
      formatHomeworldCandidateConfidenceLabel(candidate({ confidenceTier: 'possible' }))
    ).toBe('Possible')
    expect(
      formatHomeworldCandidateConfidenceLabel(
        candidate({
          confidenceTier: 'definite',
          assertedCue: true,
          locationAsserted: true,
        }),
        { includeAsserted: true }
      )
    ).toBe('Definite (asserted)')
    expect(
      formatHomeworldCandidateConfidenceLabel(
        candidate({
          confidenceTier: 'possible',
          isMostProbable: true,
          assertedCue: true,
          locationAsserted: true,
        }),
        { includeAsserted: true }
      )
    ).toBe('Possible (most probable, asserted)')
  })

  it('does not fold ownership-only assertedCue into the confidence label', () => {
    expect(
      formatHomeworldCandidateConfidenceLabel(
        candidate({
          confidenceTier: 'possible',
          isMostProbable: true,
          assertedCue: true,
          locationAsserted: false,
        }),
        { includeAsserted: true }
      )
    ).toBe('Possible (most probable)')
    expect(
      formatHomeworldCandidateConfidenceLabel(
        candidate({ confidenceTier: 'possible', assertedCue: true, locationAsserted: false }),
        { includeAsserted: true }
      )
    ).toBe('Possible')
  })

  it('uses lowercase for hover without folding asserted', () => {
    expect(
      formatHomeworldCandidateConfidenceLabel(candidate(), { casing: 'lower' })
    ).toBe('definite')
    expect(
      formatHomeworldCandidateConfidenceLabel(
        candidate({ confidenceTier: 'possible', isMostProbable: true, assertedCue: true }),
        { casing: 'lower' }
      )
    ).toBe('possible (most probable)')
  })
})

describe('formatHomeworldCandidateOwnerSlotLabel', () => {
  const roster = [
    perspectiveRow(1, 'alice', { playerId: 2, raceAdjective: 'Fed' }),
    perspectiveRow(2, 'bob', { playerId: 847, raceAdjective: 'Lizard' }),
  ]
  const playerNames = playerNamesFrom(roster, null, null)

  it('uses Title Case orphan and slot fallbacks by default', () => {
    expect(formatHomeworldCandidateOwnerSlotLabel(null, roster, playerNames)).toBe('Orphan')
    expect(formatHomeworldCandidateOwnerSlotLabel(3, roster, playerNames)).toBe('Slot 3')
    expect(formatHomeworldCandidateOwnerSlotLabel(2, roster, playerNames)).toBe('bob (Lizard)')
  })

  it('uses lowercase orphan and slot fallbacks for hover', () => {
    expect(
      formatHomeworldCandidateOwnerSlotLabel(null, roster, playerNames, { casing: 'lower' })
    ).toBe('orphan')
    expect(
      formatHomeworldCandidateOwnerSlotLabel(3, roster, playerNames, { casing: 'lower' })
    ).toBe('slot 3')
  })
})
