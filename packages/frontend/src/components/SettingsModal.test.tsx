import { describe, it, expect, beforeEach, vi } from 'vitest'
import { createRef } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import {
  BACKFILL_EARLIER_TURNS_SETTING,
  SEARCH_EFFORT_LEVEL_SETTING,
} from '../api/perGameSettingsClient'
import { holdCalls } from './perGameSettingTestFixtures'
import { SettingsModal } from './SettingsModal'
import { gameInfoShellContextFixture } from '../lib/gameInfoShellContextTestFixtures'

vi.mock('../api/perGameSettingsClient')

function renderModal() {
  const client = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  })
  return render(
    <QueryClientProvider client={client}>
      <SettingsModal onClose={() => {}} returnFocusRef={createRef<HTMLElement>()} />
    </QueryClientProvider>
  )
}
import { DiplomacyTier } from '../lib/diplomacyTier'
import { perspectiveRow } from '../lib/perspectiveRowTestFixtures'
import {
  installPlayerColorsStorePort,
  resetPlayerColorsStoreState,
  usePlayerColorsStore,
} from '../stores/playerColors'
import { useShellStore } from '../stores/shell'
import { resetPlayerColorResolutionPort } from '../lib/playerColor'

describe('SettingsModal player colors', () => {
  beforeEach(() => {
    resetPlayerColorsStoreState({
      diplomacyThreshold: DiplomacyTier.SAFE_PASSAGE,
    })
    resetPlayerColorResolutionPort()
    installPlayerColorsStorePort()
    useShellStore.setState({ gameInfoContext: null, selectedGameId: null })
  })

  it('shows empty state for per-player mode when no game is loaded', async () => {
    const user = userEvent.setup()
    renderModal()
    await user.click(screen.getByText('Player Colors'))
    expect(screen.getByText(/load a game to set player colors/i)).toBeInTheDocument()
  })

  it('lists roster and can set an override when a game is loaded', async () => {
    const user = userEvent.setup()
    useShellStore.setState({
      gameInfoContext: gameInfoShellContextFixture({
        hostTurn: 5,
        isGameFinished: false,
        perspectives: [perspectiveRow(1, 'Alice'), perspectiveRow(2, 'Bob')],
      }),
    })
    renderModal()
    await user.click(screen.getByText('Player Colors'))
    const colorInput = screen.getByLabelText(/color for alice/i) as HTMLInputElement
    expect(colorInput).toBeInTheDocument()
    fireEvent.change(colorInput, { target: { value: '#abcdef' } })
    expect(usePlayerColorsStore.getState().overrides['1']).toBe('#abcdef')
  })

  it('shows diplomacy knobs when mode is diplomacy-family', async () => {
    const user = userEvent.setup()
    renderModal()
    await user.click(screen.getByText('Player Colors'))
    await user.selectOptions(screen.getByLabelText(/color by/i), 'diplomacy_family')
    expect(screen.getByLabelText(/minimum inbound status/i)).toBeInTheDocument()
    expect(screen.getByLabelText(/diplomacy circle base color/i)).toBeInTheDocument()
    expect(screen.getByLabelText(/others base color/i)).toBeInTheDocument()
    expect(usePlayerColorsStore.getState().mode).toBe('diplomacy_family')
  })

  it('ignores invalid mode and threshold select values', async () => {
    const user = userEvent.setup()
    renderModal()
    await user.click(screen.getByText('Player Colors'))

    fireEvent.change(screen.getByLabelText(/color by/i), { target: { value: 'not_a_mode' } })
    expect(usePlayerColorsStore.getState().mode).toBe('per_player')

    await user.selectOptions(screen.getByLabelText(/color by/i), 'diplomacy_family')
    fireEvent.change(screen.getByLabelText(/minimum inbound status/i), {
      target: { value: '99' },
    })
    expect(usePlayerColorsStore.getState().diplomacyThreshold).toBe(DiplomacyTier.SAFE_PASSAGE)
  })
})

function resetInferenceSettings() {
  useShellStore.setState({
    selectedGameId: null,
    perspectiveOverrideOrdinal: null,
  })
  vi.mocked(BACKFILL_EARLIER_TURNS_SETTING.fetch).mockReset().mockResolvedValue(false)
  vi.mocked(BACKFILL_EARLIER_TURNS_SETTING.save).mockReset()
  vi.mocked(SEARCH_EFFORT_LEVEL_SETTING.fetch).mockReset().mockResolvedValue('balanced')
  vi.mocked(SEARCH_EFFORT_LEVEL_SETTING.save).mockReset()
}

describe('SettingsModal backfill earlier turns', () => {
  beforeEach(resetInferenceSettings)

  it('keeps the checkbox off and disabled until a game is selected', async () => {
    const user = userEvent.setup()
    renderModal()
    await user.click(screen.getByText('Inference', { selector: 'summary' }))
    expect(screen.getByRole('checkbox', { name: 'Backfill earlier turns' })).toBeDisabled()
    expect(screen.getByText(/select a game to change these settings/i)).toBeInTheDocument()
    expect(
      screen.getByText(/this primarily impacts fleet ledgers and scoreboard inference/i)
    ).toBeInTheDocument()
    expect(BACKFILL_EARLIER_TURNS_SETTING.save).not.toHaveBeenCalled()
  })

  it('saves one game-wide value from the checkbox', async () => {
    const user = userEvent.setup()
    useShellStore.setState({
      selectedGameId: '628580',
      perspectiveOverrideOrdinal: 2,
    })
    vi.mocked(BACKFILL_EARLIER_TURNS_SETTING.save).mockImplementation(
      async (_gameId, isOn) => isOn
    )

    renderModal()
    await user.click(screen.getByText('Inference', { selector: 'summary' }))
    const checkbox = await screen.findByRole('checkbox', { name: 'Backfill earlier turns' })
    await waitFor(() => expect(checkbox).toBeEnabled())
    expect(checkbox).not.toBeChecked()
    expect(BACKFILL_EARLIER_TURNS_SETTING.fetch).toHaveBeenCalledWith('628580')

    await user.click(checkbox)
    expect(BACKFILL_EARLIER_TURNS_SETTING.save).toHaveBeenCalledWith('628580', true)
    expect(await screen.findByRole('checkbox', { name: 'Backfill earlier turns' })).toBeChecked()
  })

  it('keeps the checkbox enabled and focused while it saves', async () => {
    const user = userEvent.setup()
    useShellStore.setState({ selectedGameId: '628580' })
    vi.mocked(BACKFILL_EARLIER_TURNS_SETTING.save).mockReturnValue(new Promise(() => {}))

    renderModal()
    await user.click(screen.getByText('Inference', { selector: 'summary' }))
    const checkbox = screen.getByRole('checkbox', { name: 'Backfill earlier turns' })
    await waitFor(() => expect(checkbox).toBeEnabled())

    await user.click(checkbox)
    await waitFor(() => expect(checkbox).toBeChecked())
    expect(checkbox).toBeEnabled()
    expect(checkbox).toHaveFocus()
  })

  it('shows the error and the saved value when a save fails', async () => {
    const user = userEvent.setup()
    useShellStore.setState({ selectedGameId: '628580' })
    vi.mocked(BACKFILL_EARLIER_TURNS_SETTING.save).mockRejectedValue(new Error('Save failed.'))

    renderModal()
    await user.click(screen.getByText('Inference', { selector: 'summary' }))
    const checkbox = screen.getByRole('checkbox', { name: 'Backfill earlier turns' })
    await waitFor(() => expect(checkbox).toBeEnabled())

    await user.click(checkbox)
    expect(await screen.findByText('Save failed.')).toBeInTheDocument()
    expect(checkbox).not.toBeChecked()
  })
})

describe('SettingsModal search effort level', () => {
  beforeEach(resetInferenceSettings)

  async function openSearchEffortSelect() {
    const user = userEvent.setup()
    renderModal()
    await user.click(screen.getByText('Inference', { selector: 'summary' }))
    return { user, select: screen.getByRole('combobox', { name: 'Search effort' }) }
  }

  it('is disabled and names no level until a game is selected', async () => {
    const { select } = await openSearchEffortSelect()
    expect(select).toBeDisabled()
    expect(select).toHaveDisplayValue('—')
    expect(SEARCH_EFFORT_LEVEL_SETTING.fetch).not.toHaveBeenCalled()
  })

  it('shows the stored level among the three, and what a change does', async () => {
    useShellStore.setState({ selectedGameId: '628580' })
    vi.mocked(SEARCH_EFFORT_LEVEL_SETTING.fetch).mockResolvedValue('thorough')

    const { select } = await openSearchEffortSelect()
    await waitFor(() => expect(select).toBeEnabled())

    expect(select).toHaveDisplayValue('Thorough')
    expect(within(select).getAllByRole('option').map((option) => option.textContent)).toEqual([
      'Fast',
      'Balanced',
      'Thorough',
    ])
    expect(
      screen.getByText('One choice for this game, shared by every perspective.')
    ).toBeInTheDocument()
    expect(
      screen.getByText(
        'A higher level waits longer and explains more rows. It does not make the top explanation more likely to be right. After you raise it, rows whose search was cut short are searched again when their scoreboard is open or next opened. Lowering it keeps saved rows. Rows already being searched finish at the old level.'
      )
    ).toBeInTheDocument()
  })

  it('saves the chosen level for the game', async () => {
    useShellStore.setState({ selectedGameId: '628580' })
    vi.mocked(SEARCH_EFFORT_LEVEL_SETTING.save).mockImplementation(async (_gameId, level) => level)

    const { user, select } = await openSearchEffortSelect()
    await waitFor(() => expect(select).toBeEnabled())
    await user.selectOptions(select, 'Fast')

    expect(vi.mocked(SEARCH_EFFORT_LEVEL_SETTING.save).mock.calls).toEqual([['628580', 'fast']])
    await waitFor(() => expect(select).toHaveDisplayValue('Fast'))
  })

  it('shows the error and the saved level when a save fails', async () => {
    useShellStore.setState({ selectedGameId: '628580' })
    vi.mocked(SEARCH_EFFORT_LEVEL_SETTING.save).mockRejectedValue(new Error('Save failed.'))

    const { user, select } = await openSearchEffortSelect()
    await waitFor(() => expect(select).toBeEnabled())
    await user.selectOptions(select, 'Thorough')

    expect(await screen.findByText('Save failed.')).toBeInTheDocument()
    expect(select).toHaveDisplayValue('Balanced')
  })

  it('saves the last of two quick changes', async () => {
    useShellStore.setState({ selectedGameId: '628580' })
    const saves = holdCalls(vi.mocked(SEARCH_EFFORT_LEVEL_SETTING.save))

    const { user, select } = await openSearchEffortSelect()
    await waitFor(() => expect(select).toBeEnabled())
    await user.selectOptions(select, 'Fast')
    await user.selectOptions(select, 'Thorough')
    saves[0].resolve('fast')
    await waitFor(() => expect(saves).toHaveLength(2))
    expect(SEARCH_EFFORT_LEVEL_SETTING.save).toHaveBeenLastCalledWith('628580', 'thorough')
    expect(select).toHaveDisplayValue('Thorough')
  })
})
