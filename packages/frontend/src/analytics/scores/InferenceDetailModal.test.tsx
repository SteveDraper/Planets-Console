import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { ScoresInferenceRowDetail } from '../../api/bff'
import { InferenceDetailModal } from './InferenceDetailModal'
import { scoresPlayerNames } from './scoresPlayerNamesTestFixture'

function detail(overrides: Partial<ScoresInferenceRowDetail> = {}): ScoresInferenceRowDetail {
  return {
    displayStatus: 'success',
    status: 'exact',
    summary: 'Best: two defense posts',
    solutionCount: 1,
    isComplete: true,
    solutions: [],
    diagnostics: {},
    ...overrides,
  }
}

const defenseSolution = {
  objectiveValue: 999,
  actions: [
    {
      actionId: 'planet_defense_posts_added_total',
      label: 'Planet defense post',
      count: 2,
    },
  ],
  militaryScoreArithmetic: {
    observedMilitaryChange: 22,
    observedMilitaryDelta2x: 44,
    explainedMilitaryChange: 22,
    explainedMilitaryDelta2x: 44,
    matchesObserved: true,
    lineItems: [
      {
        actionId: 'planet_defense_posts_added_total',
        label: 'Planet defense post',
        count: 2,
        scoreDelta2xPerUnit: 22,
        militaryChangePerUnit: 11,
        scoreDelta2xSubtotal: 44,
        militaryChangeSubtotal: 22,
      },
    ],
  },
}

describe('InferenceDetailModal', () => {
  it('shows observed constraints and military score arithmetic', () => {
    render(
      <InferenceDetailModal
        isOpen
        onClose={vi.fn()}
        playerLabel="alice (Fed)"
        playerNames={scoresPlayerNames}
        detail={detail({
          playerId: 5,
          diagnostics: {
            turn: 9,
            constraints: {
              turn: 9,
              playerId: 5,
              militaryDelta2x: 44,
              warshipDelta: 0,
              freighterDelta: 0,
              requestedPriorityPointDelta: 0,
              priorityPointConstraintNote: 'Priority points are diagnostic only',
              appliedEqualities: ['sum(scoreDelta2x * count) == 44'],
            },
            solver: { solver_status: 'OPTIMAL', wall_time_seconds: 0.42 },
          },
          solutions: [defenseSolution],
        })}
      />
    )

    expect(screen.getByRole('dialog')).toHaveTextContent('alice (Fed)')
    expect(screen.getByText('Observed constraints')).toBeInTheDocument()
    expect(screen.getByRole('dialog')).toHaveTextContent('Scoreboard row turn 9')
    expect(screen.getByRole('dialog')).toHaveTextContent('Host turn 8 deltas')
    expect(screen.getByRole('dialog')).not.toHaveTextContent('Player 5')
    // PP note and spectator delta-source note belong in Scores diagnostics panel, not modal (#48 UX).
    expect(screen.queryByText(/Priority points are diagnostic only/)).toBeNull()
    expect(screen.queryByText(/Change columns were missing/)).toBeNull()
    expect(screen.getByText('Solution 1 · Plausibility 999')).toBeInTheDocument()
    expect(screen.getByText('Planet defense post (2)')).toBeInTheDocument()
    expect(screen.getByText('Explained military change')).toBeInTheDocument()
    expect(screen.getByText('Observed military change')).toBeInTheDocument()
    expect(screen.queryByText('Best: two defense posts')).toBeNull()
    expect(screen.queryByText(/2× scale/)).toBeNull()
    expect(screen.queryByText(/appliedEqualities|scoreDelta2x \* count/)).toBeNull()
  })

  it('shows negative military change using integer halving of 2× scale', () => {
    render(
      <InferenceDetailModal
        isOpen
        onClose={vi.fn()}
        playerLabel="alice (Fed)"
        playerNames={scoresPlayerNames}
        detail={detail({
          diagnostics: {
            constraints: {
              militaryDelta2x: -107738,
              warshipDelta: 0,
              freighterDelta: 0,
            },
          },
          solutions: [],
        })}
      />
    )

    expect(screen.getByRole('dialog')).toHaveTextContent('-53869')
    expect(screen.getByRole('dialog')).not.toHaveTextContent('-53869.5')
    expect(screen.getByRole('dialog')).not.toHaveTextContent('2× scale')
  })

  it('does not render when closed', () => {
    render(
      <InferenceDetailModal
        isOpen={false}
        onClose={vi.fn()}
        playerLabel="alice (Fed)"
        playerNames={scoresPlayerNames}
        detail={detail()}
      />
    )
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('renders top-level solutions only when accelerated segments are present in diagnostics', () => {
    render(
      <InferenceDetailModal
        isOpen
        onClose={vi.fn()}
        playerLabel="alice (Fed)"
        playerNames={scoresPlayerNames}
        detail={detail({
          summary: 'Best: Missouri',
          diagnostics: {
            turn: 3,
            constraints: {
              turn: 3,
              playerId: 1,
              militaryDelta2x: 220,
              warshipDelta: 1,
              freighterDelta: 0,
            },
            accelerated_segments: [
              {
                segmentId: 'accel_window',
                hostTurn: 1,
                status: 'exact',
                solutionCount: 1,
                militaryDelta2x: 220,
                warshipDelta: 0,
                freighterDelta: 0,
                solutions: [
                  {
                    objectiveValue: 999,
                    actions: [],
                    militaryScoreArithmetic: {
                      observedMilitaryChange: 110,
                      lineItems: [
                        {
                          actionId: 'planet_defense_posts_added_total',
                          label: 'Planet defense post',
                          count: 10,
                          scoreDelta2xPerUnit: 22,
                          militaryChangePerUnit: 11,
                          scoreDelta2xSubtotal: 220,
                          militaryChangeSubtotal: 110,
                        },
                      ],
                    },
                  },
                ],
              },
            ],
          },
          solutions: [
            {
              objectiveValue: 100,
              actions: [],
              shipBuilds: [
                {
                  comboId: 'combo_13_9_3_6_8_6',
                  label: 'Missouri',
                  count: 1,
                  hullId: 13,
                },
              ],
              militaryScoreArithmetic: {
                observedMilitaryChange: 110,
                observedMilitaryDelta2x: 220,
                explainedMilitaryChange: 110,
                explainedMilitaryDelta2x: 220,
                matchesObserved: true,
                lineItems: [
                  {
                    actionId: 'combo_13_9_3_6_8_6',
                    label: 'Missouri',
                    count: 1,
                    scoreDelta2xPerUnit: 220,
                    militaryChangePerUnit: 110,
                    scoreDelta2xSubtotal: 220,
                    militaryChangeSubtotal: 110,
                  },
                ],
              },
            },
          ],
        })}
      />
    )

    expect(screen.queryByText(/Accelerated-start game/)).toBeNull()
    expect(screen.queryByText('Host turn 1 (accelerated window)')).toBeNull()
    expect(screen.getByText('Solution 1 · Plausibility 100')).toBeInTheDocument()
    expect(screen.getByText('Missouri')).toBeInTheDocument()
    const hullImage = screen.getByRole('dialog').querySelector(
      'img[src="https://mobile.planets.nu/img/hulls3d/13_p.png"]'
    )
    expect(hullImage).not.toBeNull()
  })

  it('shows minefield-decay warning when explained military exceeds observed', () => {
    render(
      <InferenceDetailModal
        isOpen
        onClose={vi.fn()}
        playerLabel="alice (Fed)"
        playerNames={scoresPlayerNames}
        detail={detail({
          solutions: [
            {
              ...defenseSolution,
              militaryScoreArithmetic: {
                ...defenseSolution.militaryScoreArithmetic,
                explainedMilitaryChange: 49,
                matchesObserved: false,
              },
            },
          ],
        })}
      />
    )

    expect(
      screen.getByText(
        'Explained military change exceeds the observed scoreboard delta - this could be due to minefield decay'
      )
    ).toBeInTheDocument()
    expect(
      screen.queryByText(/does not match the observed scoreboard delta/)
    ).toBeNull()
  })

  it('shows reconciliation warning when explained military does not match observed', () => {
    render(
      <InferenceDetailModal
        isOpen
        onClose={vi.fn()}
        playerLabel="alice (Fed)"
        playerNames={scoresPlayerNames}
        detail={detail({
          solutions: [
            {
              ...defenseSolution,
              militaryScoreArithmetic: {
                ...defenseSolution.militaryScoreArithmetic,
                explainedMilitaryChange: 20,
                matchesObserved: false,
              },
            },
          ],
        })}
      />
    )

    expect(
      screen.getByText(/Explained military change does not match the observed scoreboard delta/)
    ).toBeInTheDocument()
  })

  it('shows continuing banner while search is in flight', () => {
    render(
      <InferenceDetailModal
        isOpen
        onClose={vi.fn()}
        playerLabel="alice (Fed)"
        playerNames={scoresPlayerNames}
        detail={detail({
          isComplete: false,
          solutions: [defenseSolution],
        })}
      />
    )

    expect(
      screen.getByText('Search continuing -- more explanations may appear.')
    ).toBeInTheDocument()
    expect(
      screen.queryByText(/stopped before all alternatives were explored/)
    ).toBeNull()
  })

  it('shows paused banner for a paused row', () => {
    render(
      <InferenceDetailModal
        isOpen
        onClose={vi.fn()}
        playerLabel="alice (Fed)"
        playerNames={scoresPlayerNames}
        detail={detail({
          displayStatus: 'paused',
          isComplete: false,
          solutions: [defenseSolution],
        })}
      />
    )
    expect(
      screen.getByText('Search paused -- held explanations are current.')
    ).toBeInTheDocument()
  })

  it('shows overall inference status instead of the last solver pass status', () => {
    render(
      <InferenceDetailModal
        isOpen
        onClose={vi.fn()}
        playerLabel="koski (Crystal)"
        playerNames={scoresPlayerNames}
        detail={detail({
          status: 'exact',
          solutionCount: 2,
          summary: 'Best: Ruby cruiser; 1 alternative',
          diagnostics: {
            solver: {
              status: 'exact',
              solver_status: 'INFEASIBLE',
              wall_time_seconds: 0.12,
              stopped_reason: 'infeasible',
            },
          },
          solutions: [{ objectiveValue: 85, actions: [] }, { objectiveValue: 80, actions: [] }],
        })}
      />
    )

    expect(screen.getByRole('dialog')).toHaveTextContent('Inference exact · 0.12s')
    expect(screen.getByRole('dialog')).not.toHaveTextContent('INFEASIBLE')
    expect(screen.getByText('Solution 1 · Plausibility 85')).toBeInTheDocument()
    expect(screen.getByText('Solution 2 · Plausibility 80')).toBeInTheDocument()
  })

  it('shows family chips and a mixed-list subtitle for ship-first near-solutions', () => {
    render(
      <InferenceDetailModal
        isOpen
        onClose={vi.fn()}
        playerLabel="alice (Fed)"
        playerNames={scoresPlayerNames}
        detail={detail({
          displayStatus: 'mine_score_residual',
          status: 'mine_score_residual',
          summary: 'Mine-score leftover (27)',
          solutionCount: 2,
          unexplainedMilitaryDelta2x: 54,
          solutions: [
            {
              ...defenseSolution,
              objectiveValue: 40,
              shipFirstFamily: 'mine_overshoot',
              militaryScoreArithmetic: {
                ...defenseSolution.militaryScoreArithmetic,
                matchesObserved: false,
                explainedMilitaryChange: 49,
                explainedMilitaryDelta2x: 98,
              },
            },
            {
              objectiveValue: 30,
              actions: [],
              shipFirstFamily: 'ammo_top_up',
            },
          ],
        })}
      />
    )

    expect(screen.getByText('Mix of mine leftover and ammo top-up.')).toBeInTheDocument()
    expect(screen.getByText('Mine leftover')).toBeInTheDocument()
    expect(screen.getByText('Ammo top-up')).toBeInTheDocument()
    expect(screen.getByRole('dialog')).toHaveTextContent('Solution 1')
    expect(screen.getByRole('dialog')).toHaveTextContent('Plausibility 40')
    expect(
      screen.getByText(
        'Explained military change exceeds the observed scoreboard delta - this could be due to minefield decay'
      )
    ).toBeInTheDocument()
  })

  it('omits the mixed-list subtitle when only one ship-first family is held', () => {
    render(
      <InferenceDetailModal
        isOpen
        onClose={vi.fn()}
        playerLabel="alice (Fed)"
        playerNames={scoresPlayerNames}
        detail={detail({
          displayStatus: 'mine_score_residual',
          status: 'mine_score_residual',
          summary: 'Mine-score leftover (27)',
          solutionCount: 1,
          unexplainedMilitaryDelta2x: 54,
          solutions: [
            {
              objectiveValue: 40,
              actions: [],
              shipFirstFamily: 'mine_overshoot',
            },
          ],
        })}
      />
    )

    expect(screen.queryByText('Mix of mine leftover and ammo top-up.')).toBeNull()
    expect(screen.getByText('Mine leftover')).toBeInTheDocument()
  })

  it('shows fleet torpedo overlay input status and belief set torp ids', () => {
    render(
      <InferenceDetailModal
        isOpen
        onClose={vi.fn()}
        playerLabel="alice (Fed)"
        playerNames={scoresPlayerNames}
        detail={detail({
          fleetTorpInputStatus: 'applied',
          fleetTorpOverlayBeliefSetTorpIds: [4, 8],
        })}
      />
    )

    expect(screen.getByText('Fleet torpedo overlay input')).toBeInTheDocument()
    expect(screen.getByRole('dialog')).toHaveTextContent('persisted fleet snapshot')
    expect(screen.getByRole('dialog')).toHaveTextContent('Belief-set torpedo ids: 4, 8')
  })

  const freighterDeparture = {
    actionId: 'ship_departure:freighter:point:0',
    label: 'Ship departure (freighter)',
    count: 1,
  }

  it.each([
    ['score arithmetic', true, 'Ship departure (freighter) (1): lost, or to Bob (≤1)'],
    ['actions only', false, 'Ship departure (freighter): lost, or to Bob (≤1)'],
  ])('names who may have received a departure in a solution with %s', (_label, hasArithmetic, text) => {
    render(
      <InferenceDetailModal
        isOpen
        onClose={vi.fn()}
        playerLabel="alice (Fed)"
        playerNames={scoresPlayerNames}
        detail={detail({
          solutions: [
            {
              objectiveValue: 999,
              actions: [freighterDeparture],
              ...(hasArithmetic
                ? {
                    militaryScoreArithmetic: {
                      observedMilitaryChange: 0,
                      observedMilitaryDelta2x: 0,
                      explainedMilitaryChange: 0,
                      explainedMilitaryDelta2x: 0,
                      matchesObserved: true,
                      lineItems: [
                        {
                          ...freighterDeparture,
                          scoreDelta2xPerUnit: 0,
                          militaryChangePerUnit: 0,
                          scoreDelta2xSubtotal: 0,
                          militaryChangeSubtotal: 0,
                        },
                      ],
                    },
                  }
                : {}),
            },
          ],
          departureReceivers: [
            { shipClass: 'freighter', playerId: 4, maxCount: 1 },
            { shipClass: 'warship', playerId: 7, maxCount: 1 },
          ],
        })}
      />
    )
    const dialog = screen.getByRole('dialog')
    expect(dialog).toHaveTextContent(text)
    expect(dialog).not.toHaveTextContent('Player 7')
  })

  const storedTrade = {
    actionId: 'trade:warship:with:3:point:40',
    label: 'Trade warship with player 3',
    count: 1,
  }
  const shipBuild = { label: 'Build Missouri', count: 2 }
  const unscored = {
    scoreDelta2xPerUnit: 0,
    militaryChangePerUnit: 0,
    scoreDelta2xSubtotal: 0,
    militaryChangeSubtotal: 0,
  }

  it.each([
    ['score arithmetic', true],
    ['actions only', false],
  ])('names the other player of a stored trade in a solution with %s', (_label, hasArithmetic) => {
    render(
      <InferenceDetailModal
        isOpen
        onClose={vi.fn()}
        playerLabel="alice (Fed)"
        playerNames={scoresPlayerNames}
        detail={detail({
          solutions: [
            {
              objectiveValue: 999,
              actions: [{ ...storedTrade, counterpartyPlayerId: 3 }],
              shipBuilds: [{ ...shipBuild, comboId: 'combo_13_9_3_6_8_6' }],
              ...(hasArithmetic
                ? {
                    militaryScoreArithmetic: {
                      observedMilitaryChange: 0,
                      observedMilitaryDelta2x: 0,
                      explainedMilitaryChange: 0,
                      explainedMilitaryDelta2x: 0,
                      matchesObserved: true,
                      lineItems: [
                        { ...storedTrade, ...unscored },
                        { ...shipBuild, ...unscored, actionId: 'combo_13_9_3_6_8_6' },
                      ],
                    },
                  }
                : {}),
            },
          ],
        })}
      />
    )
    const dialog = screen.getByRole('dialog')
    expect(dialog).toHaveTextContent('Trade warship with Fred (Lizard)')
    expect(dialog).not.toHaveTextContent('player 3')
    if (hasArithmetic) {
      expect(screen.getByText('2x Build Missouri')).toBeInTheDocument()
    }
  })

  it('calls onClose from the close button', () => {
    const onClose = vi.fn()
    render(
      <InferenceDetailModal
        isOpen
        onClose={onClose}
        playerLabel="alice (Fed)"
        playerNames={scoresPlayerNames}
        detail={detail()}
      />
    )
    fireEvent.click(screen.getByRole('button', { name: 'Close' }))
    expect(onClose).toHaveBeenCalledOnce()
  })

  it('lists lattice signatures and placeholder departures without plausibility', () => {
    render(
      <InferenceDetailModal
        isOpen
        onClose={vi.fn()}
        playerLabel="alice (Fed)"
        playerNames={scoresPlayerNames}
        detail={detail({
          displayStatus: 'uncharacterized_roster',
          status: 'uncharacterized_roster',
          summary: 'Uncharacterized roster',
          leftover: { kind: 'unknown_loss_bound', lowerBound2x: 800 },
          placeholders: [
            { id: 'placeholder_departure', shipClass: 'warship', count: 2 },
          ],
          departureReceivers: [
            { shipClass: 'warship', playerId: 3, maxCount: 1, sharedTotal: 1 },
            { shipClass: 'freighter', playerId: 3, maxCount: 1, sharedTotal: 1 },
            { shipClass: 'freighter', playerId: 4, maxCount: 1 },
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
            {
              shipClass: 'freighter',
              build: {
                id: 'combo_freighter',
                hullId: 0,
                count: 1,
                buildSlotUsage: 1,
              },
              departure: {
                id: 'placeholder_departure',
                shipClass: 'freighter',
                count: 1,
              },
            },
          ],
          solutions: [],
        })}
      />
    )

    const dialog = screen.getByRole('dialog')
    expect(dialog).toHaveTextContent('Uncharacterized roster')
    expect(dialog).toHaveTextContent('Military leftover at least 400')
    expect(dialog).toHaveTextContent('Includes unknown lost-ship contribution')
    expect(dialog).toHaveTextContent(
      '2 warships departed: lost, or to Fred (≤1) (≤1 across both classes)'
    )
    expect(dialog).toHaveTextContent(
      '1 freighter departed: lost, or to Fred (≤1) (≤1 across both classes) / Bob (≤1)'
    )
    expect(dialog).toHaveTextContent('Warship lattice')
    expect(dialog).toHaveTextContent('Freighter lattice')
    expect(dialog).toHaveTextContent('Unknown military ship (1)')
    expect(dialog).toHaveTextContent('Generic freighter (1)')
    expect(dialog).not.toHaveTextContent('Plausibility')
    expect(dialog).not.toHaveTextContent('Solution 1')
  })

  it('keeps roster chrome exclusive of ranked solutions even when solutions are present', () => {
    render(
      <InferenceDetailModal
        isOpen
        onClose={vi.fn()}
        playerLabel="alice (Fed)"
        playerNames={scoresPlayerNames}
        detail={detail({
          displayStatus: 'uncharacterized_roster',
          status: 'uncharacterized_roster',
          summary: 'Uncharacterized roster',
          leftover: { kind: 'unknown_loss_bound', lowerBound2x: 800 },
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
          solutions: [
            {
              ...defenseSolution,
              shipFirstFamily: 'mine_overshoot',
            },
            {
              objectiveValue: 30,
              actions: [],
              shipFirstFamily: 'ammo_top_up',
            },
          ],
        })}
      />
    )

    const dialog = screen.getByRole('dialog')
    expect(dialog).toHaveTextContent('Uncharacterized roster')
    expect(dialog).toHaveTextContent('Military leftover at least 400')
    expect(dialog).toHaveTextContent('Warship lattice')
    expect(dialog).not.toHaveTextContent('Plausibility')
    expect(dialog).not.toHaveTextContent('Solution 1')
    expect(screen.queryByText('Mix of mine leftover and ammo top-up.')).toBeNull()
  })
})
