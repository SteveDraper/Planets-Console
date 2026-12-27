import { useShellStore } from '../../stores/shell'
import { gameInfoShellContextFixture } from '../../lib/gameInfoShellContextTestFixtures'

export const FLEET_TEST_SHELL_PLAYERS = [
  { ordinal: 1, playerId: 8, username: 'Alice', raceName: null, raceAdjective: null, eliminationTurn: null },
  { ordinal: 2, playerId: 9, username: 'Bob', raceName: null, raceAdjective: null, eliminationTurn: null },
] as const

export type FleetTestViewpointOrdinal = (typeof FLEET_TEST_SHELL_PLAYERS)[number]['ordinal']

/** Seeds a selected viewpoint from storage-only slots (no BFF eligibility fetch). */
export function seedShellViewpoint(viewpointOrdinal: FleetTestViewpointOrdinal) {
  const stored = FLEET_TEST_SHELL_PLAYERS.map((player) => player.ordinal)
  useShellStore.setState({
    selectedGameId: '628580',
    gameInfoContext: gameInfoShellContextFixture({
      perspectives: [...FLEET_TEST_SHELL_PLAYERS],
      sectorDisplayName: 'Test Sector',
    }),
    selectedTurn: 5,
    perspectiveOverrideOrdinal: viewpointOrdinal,
    storageOnlyLoad: true,
    storageAvailablePerspectives: stored,
  })
}
