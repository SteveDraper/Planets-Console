import { describe, expect, it } from 'vitest'
import type { TableDataResponse } from '../../api/bff'
import { scoresDiagnosticsFromTable } from './diagnosticsFromTable'
import { scoresPlayerNames } from './scoresPlayerNamesTestFixture'

describe('scoresDiagnosticsFromTable', () => {
  it('returns null when build inference is disabled', () => {
    const data: TableDataResponse = {
      analyticId: 'scores',
      columns: ['Player (race)'],
      rows: [['koshling']],
    }
    expect(
      scoresDiagnosticsFromTable(data, { gameId: '628580', turn: 111, perspective: 1 }, scoresPlayerNames)
    ).toBeNull()
  })

  it('extracts per-player constraints, catalog, and solver diagnostics', () => {
    const data: TableDataResponse = {
      analyticId: 'scores',
      includeBuildInference: true,
      columns: ['Player (race)', 'Build inference'],
      rows: [['koshling', '']],
      inferenceByRow: [
        {
          playerId: 8,
          displayStatus: 'failure',
          status: 'no_exact_solution',
          summary: 'No feasible build explanation found',
          solutionCount: 0,
          isComplete: true,
          solutions: [],
          diagnostics: {
            turn: 111,
            constraints: { playerId: 8, militaryDelta2x: -107738 },
            actionCatalog: { catalogSize: 9, actions: [{ id: 'planet_defense_posts_added_total' }] },
            solver: { status: 'no_exact_solution', solver_status: 'INFEASIBLE' },
          },
        },
      ],
    }

    const snapshot = scoresDiagnosticsFromTable(
      data,
      { gameId: '628580', turn: 111, perspective: 1 },
      scoresPlayerNames
    )

    expect(snapshot?.players).toHaveLength(1)
    expect(snapshot?.players[0]).toMatchObject({
      playerId: 8,
      playerLabel: 'koshling',
      turn: 111,
      status: 'no_exact_solution',
      constraints: { playerId: 8, militaryDelta2x: -107738 },
      actionCatalog: { catalogSize: 9 },
      solver: { solver_status: 'INFEASIBLE' },
    })
  })

  it('omits rows that have not received terminal diagnostics yet', () => {
    const data: TableDataResponse = {
      analyticId: 'scores',
      includeBuildInference: true,
      columns: ['Player (race)', 'Build inference'],
      rows: [['cyborg', ''], ['colonies', '']],
      inferenceByRow: [
        {
          playerId: 6,
          displayStatus: 'pending',
          status: 'pending',
          summary: 'Searching (early game bands)',
          solutionCount: 0,
          isComplete: false,
          solutions: [],
          diagnostics: {},
        },
        {
          playerId: 11,
          displayStatus: 'success',
          status: 'pending',
          summary: 'Searching (early game bands)',
          solutionCount: 1,
          isComplete: false,
          solutions: [
            {
              objectiveValue: 10,
              actions: [{ actionId: 'a1', label: 'Build Cobol', count: 1 }],
            },
          ],
          diagnostics: {},
        },
      ],
    }

    const snapshot = scoresDiagnosticsFromTable(
      data,
      { gameId: '628580', turn: 3, perspective: 1 },
      scoresPlayerNames
    )

    expect(snapshot?.players).toEqual([])
  })

  it('falls back to constraints.playerId when playerId is omitted on the row detail', () => {
    const data: TableDataResponse = {
      analyticId: 'scores',
      includeBuildInference: true,
      columns: ['Player (race)', 'Build inference'],
      rows: [['koshling', '']],
      inferenceByRow: [
        {
          displayStatus: 'failure',
          status: 'no_exact_solution',
          summary: 'No feasible build explanation found',
          solutionCount: 0,
          isComplete: true,
          solutions: [],
          diagnostics: {
            turn: 111,
            constraints: { playerId: 8, militaryDelta2x: -107738 },
            actionCatalog: { catalogSize: 9, actions: [] },
            solver: { status: 'no_exact_solution' },
          },
        },
      ],
    }

    const snapshot = scoresDiagnosticsFromTable(
      data,
      { gameId: '628580', turn: 111, perspective: 1 },
      scoresPlayerNames
    )

    expect(snapshot?.players[0]?.playerId).toBe(8)
    expect(snapshot?.players[0]?.constraints?.militaryDelta2x).toBe(-107738)
  })

  it('summarizes a solved row by its best solution', () => {
    const data: TableDataResponse = {
      analyticId: 'scores',
      includeBuildInference: true,
      columns: ['Player (race)', 'Build inference'],
      rows: [['koshling', '']],
      inferenceByRow: [
        {
          playerId: 8,
          displayStatus: 'success',
          status: 'exact',
          summary: 'Best: Trade warship with player 3',
          solutionCount: 1,
          isComplete: true,
          solutions: [
            {
              objectiveValue: 1,
              actions: [
                {
                  actionId: 'trade:warship:with:3:point:40',
                  label: 'Trade warship with player 3',
                  count: 1,
                  counterpartyPlayerId: 3,
                },
              ],
            },
          ],
          diagnostics: { turn: 111 },
        },
      ],
    }

    const snapshot = scoresDiagnosticsFromTable(
      data,
      { gameId: '628580', turn: 111, perspective: 1 },
      scoresPlayerNames
    )

    expect(snapshot?.players[0]?.summary).toBe('Best: Trade warship with Fred')
  })
})
