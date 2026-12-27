import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { ScoresTableWithInferenceData } from '../../api/bff'
import { scoresPlayerNames } from './scoresPlayerNamesTestFixture'
import { ScoresTableView } from './ScoresTableView'

const testScope = {
  gameId: '628580',
  turn: 6,
  perspective: 1,
}

const idleGlobalInferencePause = {
  isGloballyPaused: false,
  isPending: false,
  error: null,
  pauseGlobally: vi.fn(),
  resumeGlobally: vi.fn(),
  syncPausedFromStream: vi.fn(),
}

function tableData(
  overrides: Partial<ScoresTableWithInferenceData> &
    Pick<ScoresTableWithInferenceData, 'columns' | 'rows' | 'inferenceByRow'>
): ScoresTableWithInferenceData {
  return {
    analyticId: 'scores',
    includeBuildInference: true,
    ...overrides,
  }
}

describe('ScoresTableView', () => {
  it('keeps priority points in the data column when build inference column is appended', () => {
    render(
      <ScoresTableView
        isBackfillOn={false}
        playerNames={scoresPlayerNames}
        analyticScope={testScope}
        data={tableData({
          columns: [
            'Player (race)',
            'Planets',
            'Starbases',
            'War Ships',
            'Freighters',
            'Military',
            'Priority Points',
            'Build inference',
          ],
          rows: [
            [
              'alice (Fed)',
              '10 (+1)',
              '5',
              '3',
              '2',
              '1000 (-50)',
              '217 (+54)',
            ],
          ],
          inferenceByRow: [
            {
              displayStatus: 'success',
              status: 'exact',
              summary: 'Best: one build',
              solutionCount: 1,
              isComplete: true,
              solutions: [],
              diagnostics: {},
            },
          ],
        })}
      />
    )

    expect(screen.getByText('217 (+54)')).toBeInTheDocument()
    expect(screen.getByLabelText('Best: one build')).toBeInTheDocument()
  })

  it('renders inference status from inferenceByRow when row has no placeholder cell', () => {
    render(
      <ScoresTableView
        isBackfillOn={false}
        playerNames={scoresPlayerNames}
        analyticScope={testScope}
        data={tableData({
          columns: ['Player (race)', 'Military', 'Build inference'],
          rows: [['alice (Fed)', '', '', '', '', '100', '']],
          inferenceByRow: [
            {
              displayStatus: 'success',
              status: 'exact',
              summary: 'Best: one build',
              solutionCount: 1,
              isComplete: true,
              solutions: [],
              diagnostics: {},
            },
          ],
        })}
      />
    )

    expect(screen.getByLabelText('Best: one build')).toBeInTheDocument()
    expect(screen.getByText('100')).toBeInTheDocument()
  })

  it('ignores a legacy trailing empty cell when resolving data column values', () => {
    render(
      <ScoresTableView
        isBackfillOn={false}
        playerNames={scoresPlayerNames}
        analyticScope={testScope}
        data={tableData({
          columns: ['Player (race)', 'Military', 'Build inference'],
          rows: [['alice (Fed)', '', '', '', '', '100', '']],
          inferenceByRow: [
            {
              displayStatus: 'failure',
              status: 'time_limited',
              summary: 'Inference timed out before finding a solution',
              solutionCount: 0,
              isComplete: true,
              solutions: [],
              diagnostics: {},
            },
          ],
        })}
      />
    )

    expect(
      screen.getByLabelText('Inference timed out before finding a solution')
    ).toBeInTheDocument()
    expect(screen.getByText('100')).toBeInTheDocument()
  })

  it('opens inference detail modal when failure icon is clicked', () => {
    render(
      <ScoresTableView
        isBackfillOn={false}
        playerNames={scoresPlayerNames}
        analyticScope={testScope}
        data={tableData({
          columns: ['Player (race)', 'Build inference'],
          rows: [['alice (Fed)']],
          inferenceByRow: [
            {
              displayStatus: 'failure',
              status: 'no_exact_solution',
              summary: 'No feasible build explanation found',
              solutionCount: 0,
              isComplete: true,
              solutions: [],
              diagnostics: {},
            },
          ],
        })}
      />
    )

    fireEvent.click(screen.getByLabelText('No feasible build explanation found'))
    expect(screen.getByRole('dialog')).toHaveTextContent('No feasible build explanation found')
  })

  it('mutes skip cells and does not open a modal', () => {
    render(
      <ScoresTableView
        isBackfillOn={false}
        playerNames={scoresPlayerNames}
        analyticScope={testScope}
        data={tableData({
          columns: ['Player (race)', 'Build inference'],
          rows: [['alice (Fed)']],
          inferenceByRow: [
            {
              displayStatus: 'skipped',
              status: 'dead',
              summary: 'Player is dead',
              solutionCount: 0,
              isComplete: true,
              solutions: [],
              diagnostics: {},
              placeholders: [],
            },
          ],
        })}
      />
    )

    const skipCell = screen.getByLabelText('Player is dead')
    fireEvent.click(skipCell)
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('renders distinct residual leftover markers and opens existing detail', () => {
    const { rerender } = render(
      <ScoresTableView
        isBackfillOn={false}
        playerNames={scoresPlayerNames}
        analyticScope={testScope}
        data={tableData({
          columns: ['Player (race)', 'Build inference'],
          rows: [['alice (Fed)']],
          inferenceByRow: [
            {
              displayStatus: 'moderate_residual',
              status: 'moderate_residual',
              summary: 'Moderate military leftover (11)',
              solutionCount: 0,
              isComplete: true,
              solutions: [],
              diagnostics: {},
              placeholders: [],
              unexplainedMilitaryDelta2x: 22,
            },
          ],
        })}
      />
    )

    fireEvent.click(screen.getByLabelText('Moderate military leftover (11)'))
    expect(screen.getByRole('dialog')).toHaveTextContent('Moderate military leftover (11)')
    expect(screen.getByText('11')).toBeInTheDocument()

    rerender(
      <ScoresTableView
        isBackfillOn={false}
        playerNames={scoresPlayerNames}
        analyticScope={testScope}
        data={tableData({
          columns: ['Player (race)', 'Build inference'],
          rows: [['alice (Fed)']],
          inferenceByRow: [
            {
              displayStatus: 'mine_score_residual',
              status: 'mine_score_residual',
              summary: 'Mine-score leftover (27)',
              solutionCount: 0,
              isComplete: true,
              solutions: [],
              diagnostics: {},
              placeholders: [],
              unexplainedMilitaryDelta2x: 54,
            },
          ],
        })}
      />
    )

    fireEvent.click(screen.getByLabelText('Mine-score leftover (27)'))
    expect(screen.getByRole('dialog')).toHaveTextContent('Mine-score leftover (27)')
    expect(screen.getByText('27')).toBeInTheDocument()
  })

  it('shows a blue count badge for complete mine-score residual with ship-first near-solutions', () => {
    render(
      <ScoresTableView
        isBackfillOn={false}
        playerNames={scoresPlayerNames}
        analyticScope={testScope}
        data={tableData({
          columns: ['Player (race)', 'Build inference'],
          rows: [['alice (Fed)']],
          inferenceByRow: [
            {
              displayStatus: 'mine_score_residual',
              status: 'mine_score_residual',
              summary: 'Mine-score leftover (27)',
              solutionCount: 2,
              isComplete: true,
              solutions: [
                {
                  objectiveValue: 10,
                  actions: [],
                  shipFirstFamily: 'mine_overshoot',
                },
                {
                  objectiveValue: 8,
                  actions: [],
                  shipFirstFamily: 'ammo_top_up',
                },
              ],
              diagnostics: {},
              placeholders: [],
              unexplainedMilitaryDelta2x: 54,
            },
          ],
        })}
      />
    )

    const badge = screen.getByLabelText(
      '2 probable builds. Mix of mine leftover and ammo top-up. Leftover 27.'
    )
    expect(badge).toHaveTextContent('2')
    expect(badge.className).toContain('text-sky-400')
    expect(screen.queryByText('27')).toBeNull()
    fireEvent.click(badge)
    expect(screen.getByRole('dialog')).toHaveTextContent('Solution 1')
  })

  it('renders uncharacterized roster as a distinct non-exact cell with bound leftover', () => {
    render(
      <ScoresTableView
        isBackfillOn={false}
        playerNames={scoresPlayerNames}
        analyticScope={testScope}
        data={tableData({
          columns: ['Player (race)', 'Build inference'],
          rows: [['alice (Fed)']],
          inferenceByRow: [
            {
              displayStatus: 'uncharacterized_roster',
              status: 'uncharacterized_roster',
              summary: 'Uncharacterized roster',
              solutionCount: 0,
              isComplete: true,
              solutions: [],
              diagnostics: {},
              leftover: { kind: 'unknown_loss_bound', lowerBound2x: 800 },
              placeholders: [
                { id: 'placeholder_departure', shipClass: 'warship', count: 1 },
              ],
              latticeSignatures: [
                {
                  shipClass: 'warship',
                  build: {
                    id: 'unknown_military_ship',
                    hullId: -1,
                    count: 1,
                    buildSlotUsage: 1,
                  },
                  departure: {
                    id: 'placeholder_departure',
                    shipClass: 'warship',
                    count: 1,
                  },
                },
              ],
            },
          ],
        })}
      />
    )

    const cell = screen.getByLabelText(
      'Uncharacterized roster. Military leftover at least 400. Includes unknown lost-ship contribution.'
    )
    expect(cell).toHaveTextContent('≥400')
    expect(cell).not.toHaveTextContent(/^400$/)
    expect(cell.className).toContain('text-teal-300')
    expect(cell.className).not.toContain('text-emerald')
    fireEvent.click(cell)
    const dialog = screen.getByRole('dialog')
    expect(dialog).toHaveTextContent('Lattice signatures')
    expect(dialog).toHaveTextContent('Warship lattice')
    expect(dialog).not.toHaveTextContent('Plausibility')
    expect(dialog).toHaveTextContent('Includes unknown lost-ship contribution')
  })

  it('opens inference detail modal when success icon is clicked', () => {
    render(
      <ScoresTableView
        isBackfillOn={false}
        playerNames={scoresPlayerNames}
        analyticScope={testScope}
        data={tableData({
          columns: ['Player (race)', 'Build inference'],
          rows: [['alice (Fed)']],
          inferenceByRow: [
            {
              displayStatus: 'success',
              status: 'exact',
              summary: 'Best: one build',
              solutionCount: 1,
              isComplete: true,
              solutions: [{ objectiveValue: 1, actions: [] }],
              diagnostics: {},
            },
          ],
        })}
      />
    )

    fireEvent.click(screen.getByLabelText('Best: no actions'))
    const dialog = screen.getByRole('dialog')
    expect(dialog).toHaveTextContent('alice (Fed)')
    expect(dialog).toHaveTextContent('Solution 1')
  })

  it('shows global pause control beside the build inference column title', () => {
    render(
      <ScoresTableView
        isBackfillOn={false}
        playerNames={scoresPlayerNames}
        analyticScope={testScope}
        globalInferencePause={idleGlobalInferencePause}
        data={tableData({
          columns: ['Player (race)', 'Build inference'],
          rows: [['alice (Fed)']],
          inferenceByRow: [
            {
              displayStatus: 'pending',
              status: 'time_limited',
              summary: 'Still searching',
              solutionCount: 0,
              isComplete: false,
              solutions: [],
              diagnostics: {},
            },
          ],
        })}
      />
    )

    expect(screen.getByLabelText('Pause all build inference for this turn')).toBeInTheDocument()
    expect(screen.queryByLabelText('Resume all build inference for this turn')).toBeNull()
  })

  it('animates the solution count badge while search is ongoing', () => {
    const { container } = render(
      <ScoresTableView
        isBackfillOn={false}
        playerNames={scoresPlayerNames}
        analyticScope={testScope}
        data={tableData({
          columns: ['Player (race)', 'Build inference'],
          rows: [['alice (Fed)']],
          inferenceByRow: [
            {
              displayStatus: 'success',
              status: 'exact',
              summary: 'Searching: 2 solutions so far',
              solutionCount: 2,
              isComplete: false,
              solutions: [],
              diagnostics: {},
            },
          ],
        })}
      />
    )

    expect(container.querySelector('.inference-border-dot')).not.toBeNull()
    expect(container.querySelector('.border-dashed')).not.toBeNull()
  })

  it('shows dotted zero count for pending rows instead of an hourglass', () => {
    render(
      <ScoresTableView
        isBackfillOn={false}
        playerNames={scoresPlayerNames}
        analyticScope={testScope}
        data={tableData({
          columns: ['Player (race)', 'Build inference'],
          rows: [['alice (Fed)']],
          inferenceByRow: [
            {
              displayStatus: 'pending',
              status: 'pending',
              summary: 'Still searching',
              solutionCount: 0,
              isComplete: false,
              solutions: [],
              diagnostics: {},
            },
          ],
        })}
      />
    )

    expect(screen.getByLabelText('Still searching')).toHaveTextContent('0')
    expect(screen.queryByLabelText('Still searching')?.className).toContain('border-dashed')
  })

  it('does not animate paused rows', () => {
    const { container } = render(
      <ScoresTableView
        isBackfillOn={false}
        playerNames={scoresPlayerNames}
        analyticScope={testScope}
        data={tableData({
          columns: ['Player (race)', 'Build inference'],
          rows: [['alice (Fed)']],
          inferenceByRow: [
            {
              displayStatus: 'paused',
              status: 'paused',
              summary: 'Paused with 2 held solution(s)',
              solutionCount: 2,
              isComplete: false,
              solutions: [],
              diagnostics: {},
            },
          ],
        })}
      />
    )

    expect(container.querySelector('.inference-border-dot')).toBeNull()
    expect(screen.getByLabelText('Paused with 2 held solution(s)')).toHaveTextContent('2')
  })

  it('shows dotted zero for paused rows that have not started yet', () => {
    render(
      <ScoresTableView
        isBackfillOn={false}
        playerNames={scoresPlayerNames}
        analyticScope={testScope}
        data={tableData({
          columns: ['Player (race)', 'Build inference'],
          rows: [['alice (Fed)']],
          inferenceByRow: [
            {
              displayStatus: 'paused',
              status: 'paused',
              summary: 'Build inference paused',
              solutionCount: 0,
              isComplete: false,
              solutions: [],
              diagnostics: {},
            },
          ],
        })}
      />
    )

    const badge = screen.getByLabelText('Build inference paused')
    expect(badge).toHaveTextContent('0')
    expect(badge.className).toContain('border-dashed')
  })

  it('shows scope banner when any row has pending fleet torp input', () => {
    render(
      <ScoresTableView
        isBackfillOn={false}
        playerNames={scoresPlayerNames}
        analyticScope={testScope}
        data={tableData({
          columns: ['Player (race)', 'Build inference'],
          rows: [['alice (Fed)', '']],
          inferenceByRow: [
            {
              displayStatus: 'success',
              status: 'exact',
              summary: 'Best: one build',
              solutionCount: 1,
              isComplete: true,
              solutions: [],
              diagnostics: {},
              fleetTorpInputStatus: 'pending',
            },
          ],
        })}
      />
    )

    expect(
      screen.getByText(/Prior-turn fleet data is still loading for one player/)
    ).toBeInTheDocument()
    expect(
      screen.getByLabelText(/Best: one build\. Prior-turn fleet torpedo overlay pending/)
    ).toBeInTheDocument()
  })

  it('scrolls the table body in a bounded region with a sticky header row', () => {
    const { container } = render(
      <ScoresTableView
        isBackfillOn={false}
        playerNames={scoresPlayerNames}
        analyticScope={testScope}
        data={tableData({
          columns: ['Player (race)', 'Military'],
          rows: [['alice (Fed)', '1000']],
          inferenceByRow: [
            {
              displayStatus: 'pending',
              status: 'pending',
              summary: 'Build inference in progress',
              solutionCount: 0,
              isComplete: false,
              solutions: [],
              diagnostics: {},
            },
          ],
        })}
      />
    )

    const scrollRegion = container.querySelector('.overflow-auto')
    expect(scrollRegion).not.toBeNull()
    expect(scrollRegion?.className).toContain('max-h-')

    const header = screen.getByRole('columnheader', { name: 'Player (race)' })
    expect(header.className).toContain('sticky')
    expect(header.className).toContain('top-0')
  })

  it('shows turn load without inference status or the fleet torpedo indicator', () => {
    render(
      <ScoresTableView
        isBackfillOn={false}
        playerNames={scoresPlayerNames}
        analyticScope={testScope}
        data={tableData({
          columns: ['Player (race)', 'Build inference'],
          rows: [['alice (Fed)']],
          inferenceByRow: [
            {
              playerId: 3,
              displayStatus: 'pending',
              status: 'turn_load',
              summary: '',
              solutionCount: 0,
              isComplete: false,
              solutions: [],
              diagnostics: {},
              freshness: { label: 'turn-load', gaps: [] },
              fleetTorpInputStatus: 'pending',
            },
          ],
        })}
      />
    )

    const label = screen.getByText('Turn load')
    expect(label.className).toContain('text-slate-400')
    expect(screen.queryByLabelText('Build inference in progress')).toBeNull()
    expect(screen.queryByText('—')).toBeNull()
    expect(screen.getByLabelText('Adjust buildable hull catalog')).toBeInTheDocument()
    expect(screen.queryByLabelText(/fleet torpedo/i)).toBeNull()
  })

  it('passes the Backfill setting to the Partial hover', () => {
    const partialRow = {
      playerId: 3,
      displayStatus: 'success' as const,
      status: 'exact',
      summary: 'Best build',
      solutionCount: 0,
      isComplete: true,
      solutions: [],
      diagnostics: {},
      placeholders: [],
      freshness: { label: 'partial' as const, gaps: ['prior_fleet_incomplete' as const] },
    }
    const data = tableData({
      columns: ['Player (race)', 'Build inference'],
      rows: [['alice (Fed)']],
      inferenceByRow: [partialRow],
    })
    const { rerender } = render(
      <ScoresTableView
        isBackfillOn={false}
        playerNames={scoresPlayerNames}
        analyticScope={testScope}
        data={data}
      />
    )
    expect(screen.getByText('Partial')).toHaveAttribute(
      'title',
      'Built on a previous-turn fleet that is missing or not final. Turn on Backfill earlier turns to fill this in.'
    )

    rerender(
      <ScoresTableView
        isBackfillOn
        playerNames={scoresPlayerNames}
        analyticScope={testScope}
        data={data}
      />
    )
    expect(screen.getByText('Partial')).toHaveAttribute(
      'title',
      'Built on a previous-turn fleet that is missing or not final.'
    )
  })

  it('shows Provisional beside a stored skip and the searching badge', () => {
    const { rerender } = render(
      <ScoresTableView
        isBackfillOn={false}
        playerNames={scoresPlayerNames}
        analyticScope={testScope}
        data={tableData({
          columns: ['Player (race)', 'Build inference'],
          rows: [['alice (Fed)']],
          inferenceByRow: [
            {
              playerId: 3,
              displayStatus: 'skipped',
              status: 'dead',
              summary: 'Player is dead',
              solutionCount: 0,
              isComplete: true,
              solutions: [],
              diagnostics: {},
              placeholders: [],
              freshness: { label: 'provisional', gaps: ['fleet_history_behind_mark'] },
            },
          ],
        })}
      />
    )

    expect(screen.getByText('Provisional').className).toContain('text-amber-300')
    expect(screen.getByText('Provisional')).toHaveAttribute(
      'title',
      'Earlier fleet history may have changed since this was saved. Updating.'
    )
    expect(screen.getByLabelText('Player is dead')).toBeInTheDocument()

    rerender(
      <ScoresTableView
        isBackfillOn={false}
        playerNames={scoresPlayerNames}
        analyticScope={testScope}
        data={tableData({
          columns: ['Player (race)', 'Build inference'],
          rows: [['alice (Fed)']],
          inferenceByRow: [
            {
              playerId: 3,
              displayStatus: 'pending',
              status: 'pending',
              summary: 'Build inference in progress',
              solutionCount: 0,
              isComplete: false,
              solutions: [],
              diagnostics: {},
              freshness: { label: 'provisional', gaps: ['fleet_history_behind_mark'] },
            },
          ],
        })}
      />
    )

    expect(screen.getByText('Provisional')).toBeInTheDocument()
    expect(screen.getByLabelText('Build inference in progress')).toBeInTheDocument()
  })
})
