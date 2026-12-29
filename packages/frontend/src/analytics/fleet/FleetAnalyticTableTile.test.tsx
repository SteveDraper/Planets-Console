import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { ReactNode } from 'react'
import type { AnalyticShellScope } from '../../api/bff'
import { useFleetPlayerVisibilityStore } from '../../stores/fleetPlayerVisibility'
import { useSessionStore } from '../../stores/session'
import { useShellStore } from '../../stores/shell'
import { gameInfoShellContextFixture } from '../../lib/gameInfoShellContextTestFixtures'
import { perspectiveRow } from '../../lib/perspectiveRowTestFixtures'
import { turnEnsureQueryKey, type TurnEnsureResult } from '../../shell/shellContext'
import { FleetAnalyticTableTile } from './FleetAnalyticTableTile'
import { FleetStreamPlayersProvider } from './FleetStreamPlayersProvider'
import { pendingFleetPlayerStreamSlice } from './fleetTablePlayerStreamState'
import { seedShellViewpoint, FLEET_TEST_SHELL_PLAYERS } from './fleetTestShell'

vi.mock('../../api/bff', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/bff')>()
  return {
    ...actual,
    fetchFleetComponentCatalog: vi.fn(),
    fetchFleetTableStream: vi.fn(),
  }
})

vi.mock('../../api/perGameSettingsClient')

import { fetchFleetComponentCatalog, fetchFleetTableStream } from '../../api/bff'
import { BACKFILL_EARLIER_TURNS_SETTING } from '../../api/perGameSettingsClient'

const sampleScope: AnalyticShellScope = {
  gameId: '628580',
  turn: 5,
  perspective: 1,
}

function pendingStreamPlayersById() {
  return new Map(
    FLEET_TEST_SHELL_PLAYERS.map((player) => [
      player.playerId,
      pendingFleetPlayerStreamSlice(),
    ])
  )
}

function createWrapper(
  client: QueryClient,
  streamPlayersById = pendingStreamPlayersById()
) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return (
      <QueryClientProvider client={client}>
        <FleetStreamPlayersProvider streamPlayersById={streamPlayersById}>
          {children}
        </FleetStreamPlayersProvider>
      </QueryClientProvider>
    )
  }
}

describe('FleetAnalyticTableTile', () => {
  beforeEach(() => {
    vi.mocked(BACKFILL_EARLIER_TURNS_SETTING.fetch).mockResolvedValue(false)
    useFleetPlayerVisibilityStore.setState({ overrides: {} })
    useShellStore.setState({
      selectedGameId: null,
      gameInfoContext: null,
      selectedTurn: null,
      perspectiveOverrideOrdinal: null,
      storageOnlyLoad: false,
      storageAvailablePerspectives: null,
    })
    seedShellViewpoint(1)
    vi.mocked(fetchFleetComponentCatalog).mockResolvedValue({
      hulls: { '13': 'Cruiser A' },
      engines: {},
      beams: {},
      torpedoes: {},
    })
    vi.mocked(fetchFleetTableStream).mockImplementation(async () => {})
  })

  it('renders visible player tiles immediately in pending state before stream events', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })

    render(
      <FleetAnalyticTableTile
        analyticScope={sampleScope}
        fetchEnabled
      />,
      { wrapper: createWrapper(client) }
    )

    expect(screen.getByRole('region', { name: 'Alice fleet table' })).toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'Bob fleet table' })).toBeInTheDocument()
    expect(screen.queryByText('Turn load')).not.toBeInTheDocument()
    expect(screen.queryByText('Fleet materialization in progress')).not.toBeInTheDocument()
    expect(screen.queryByText('Waiting for fleet records.')).not.toBeInTheDocument()
    expect(screen.queryByText('No active fleet records.')).not.toBeInTheDocument()
  })

  it("titles an eliminated player's tile with the viewed turn's name", () => {
    useShellStore.setState({
      gameInfoContext: gameInfoShellContextFixture({
        perspectives: [
          perspectiveRow(1, 'dead', { playerId: 8, raceAdjective: 'Fed', eliminationTurn: 49 }),
        ],
      }),
    })
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { name, credentialsRevision } = useSessionStore.getState()
    client.setQueryData<TurnEnsureResult>(
      turnEnsureQueryKey(sampleScope, name, credentialsRevision),
      {
        turnUsernamesByPlayerId: new Map([[8, 'dougp314']]),
        turnRelations: [],
        turnContentFingerprint: 'turn-content',
      }
    )

    render(<FleetAnalyticTableTile analyticScope={sampleScope} fetchEnabled />, {
      wrapper: createWrapper(client),
    })

    expect(screen.getByRole('region', { name: 'dougp314 (Fed) fleet table' })).toBeInTheDocument()
  })

  it('loads component catalog without owning the fleet stream connect', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })

    render(
      <FleetAnalyticTableTile
        analyticScope={sampleScope}
        fetchEnabled
      />,
      { wrapper: createWrapper(client) }
    )

    await screen.findByRole('region', { name: 'Alice fleet table' })
    expect(fetchFleetComponentCatalog).toHaveBeenCalled()
    expect(fetchFleetTableStream).not.toHaveBeenCalled()
  })
})
