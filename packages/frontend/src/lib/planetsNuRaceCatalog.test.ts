import { describe, it, expect } from 'vitest'
import hostTurn from '../../../api/tests/fixtures/inference_corpus/628580/1/turns/1.json'
import { planetsNuRaceFromCatalog } from './planetsNuRaceCatalog'

describe('planetsNuRaceFromCatalog', () => {
  it('matches the names and adjectives of the host race table', () => {
    const hostRaces = hostTurn.races.filter((race) => race.id !== 0)
    expect(hostRaces).toHaveLength(12)
    for (const { id, name, adjective } of hostRaces) {
      expect(planetsNuRaceFromCatalog(id)).toEqual({ id, name, adjective })
    }
  })

  it('returns null for race id 0 and unknown ids', () => {
    expect(planetsNuRaceFromCatalog(0)).toBeNull()
    expect(planetsNuRaceFromCatalog(99)).toBeNull()
  })
})
