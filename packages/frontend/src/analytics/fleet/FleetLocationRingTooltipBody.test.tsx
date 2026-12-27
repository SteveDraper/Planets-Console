import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { expect, it } from 'vitest'
import { perspectiveRow } from '../../lib/perspectiveRowTestFixtures'
import { playerNamesFrom } from '../../lib/playerNames'
import { FleetLocationRingTooltipBody } from './FleetLocationRingTooltipBody'
import { buildFleetLocationRingStacks, type FleetLocationRingShip } from './fleetLocationRings'

function ship(playerId: number): FleetLocationRingShip {
  return {
    recordId: `ship-${playerId}`,
    playerId,
    shipIdLabel: String(playerId),
    hullId: null,
    hullLabel: 'Hull',
    warp: null,
    hostMilitaryPoints: null,
    x: 10,
    y: 20,
  }
}

it('heads each group of ships with the short player name', () => {
  const [stack] = buildFleetLocationRingStacks([ship(8), ship(3)])
  const playerNames = playerNamesFrom(
    [
      perspectiveRow(1, 'Fred', { playerId: 8, raceAdjective: 'Lizard' }),
      perspectiveRow(2, 'dead', { playerId: 3, raceAdjective: 'Fed' }),
    ],
    null,
    null
  )

  render(
    <QueryClientProvider client={new QueryClient()}>
      <FleetLocationRingTooltipBody stack={stack!} playerNames={playerNames} analyticScope={null} />
    </QueryClientProvider>
  )

  expect(screen.getByText('Fred')).toBeInTheDocument()
  expect(screen.getByText('dead (Fed)')).toBeInTheDocument()
})
