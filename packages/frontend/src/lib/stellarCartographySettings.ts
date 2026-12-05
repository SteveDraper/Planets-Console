import type { GameSettings } from '../api/bff'
import type { StellarCartographySettingsGates } from '../analytics/stellar-cartography/layers'

export function stellarCartographySettingsGatesFromGameSettings(
  settings: GameSettings
): StellarCartographySettingsGates {
  return {
    debrisDiskBorders: settings.ndebrisdiscs > 0,
    starClusters: settings.stars > 0,
    neutronClusters: settings.neutrinostars > 0,
    nebulae: settings.nebulas > 0,
    ionStorms: settings.maxions > 0,
    wormholes: settings.maxwormholes > 0,
    blackHoles: settings.blackholes > 0,
  }
}
