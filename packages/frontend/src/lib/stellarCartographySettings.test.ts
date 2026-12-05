import { describe, expect, it } from 'vitest'
import { stellarCartographySettingsGatesFromGameSettings } from './stellarCartographySettings'
import { gameSettingsFixture } from './gameInfoTestFixtures'

describe('stellarCartographySettingsGatesFromGameSettings', () => {
  it('returns all false when every count is zero', () => {
    expect(stellarCartographySettingsGatesFromGameSettings(gameSettingsFixture())).toEqual({
      debrisDiskBorders: false,
      starClusters: false,
      neutronClusters: false,
      nebulae: false,
      ionStorms: false,
      wormholes: false,
      blackHoles: false,
    })
  })

  it('enables gates from positive settings counts', () => {
    const settings = gameSettingsFixture({
      ndebrisdiscs: 2,
      stars: 13,
      neutrinostars: 2,
      nebulas: 91,
      maxions: 5,
      maxwormholes: 56,
      blackholes: 1,
    })
    expect(stellarCartographySettingsGatesFromGameSettings(settings)).toEqual({
      debrisDiskBorders: true,
      starClusters: true,
      neutronClusters: true,
      nebulae: true,
      ionStorms: true,
      wormholes: true,
      blackHoles: true,
    })
  })
})
