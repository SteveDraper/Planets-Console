import { describe, it, expect } from 'vitest'
import { planetsNuRaceDisplayNameFromCatalog } from './planetsNuRaceDisplayName'

describe('planetsNuRaceDisplayNameFromCatalog', () => {
  it('returns known HOST ids', () => {
    expect(planetsNuRaceDisplayNameFromCatalog(1)).toBe('The Solar Federation')
    expect(planetsNuRaceDisplayNameFromCatalog(11)).toBe('The Colonies of Man')
  })

  it('returns null for unknown ids', () => {
    expect(planetsNuRaceDisplayNameFromCatalog(99)).toBeNull()
  })
})
