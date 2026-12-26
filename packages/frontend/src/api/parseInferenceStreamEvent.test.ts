import { describe, expect, it } from 'vitest'
import { parseInferenceStreamEvent } from './parseInferenceStreamEvent'

describe('parseInferenceStreamEvent', () => {
  it('parses solution events with accelerated segment metadata', () => {
    const event = parseInferenceStreamEvent(
      JSON.stringify({
        type: 'solution',
        segmentId: 'reported_host_turn',
        scoreboardDeltaSource: 'accelerated_segment',
        solutions: [
          {
            objectiveValue: 12,
            actions: [{ actionId: 'a1', label: 'Fighter', count: 2 }],
          },
        ],
      })
    )
    expect(event).toMatchObject({
      type: 'solution',
      segmentId: 'reported_host_turn',
      scoreboardDeltaSource: 'accelerated_segment',
    })
  })

  it('parses counterpartyPlayerId on solution actions', () => {
    const event = parseInferenceStreamEvent(
      JSON.stringify({
        type: 'solution',
        solutions: [
          {
            objectiveValue: 0,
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
      })
    )
    expect(event?.type).toBe('solution')
    if (event?.type === 'solution') {
      expect(event.solutions[0]?.actions[0]?.counterpartyPlayerId).toBe(3)
    }
  })

  const arrivalSolutionLine = (donorRecords?: unknown): string =>
    JSON.stringify({
      type: 'solution',
      solutions: [
        {
          objectiveValue: 0,
          actions: [
            { actionId: 'acquired:warship:from:3', label: 'Acquired', count: 1, donorRecords },
          ],
        },
      ],
    })

  it.each([
    ['the donor records of a recorded arrival', [{ recordId: 'given', total2x: 500 }]],
    ['no donor records for an interval arrival', undefined],
  ])('keeps %s', (_label, donorRecords) => {
    const event = parseInferenceStreamEvent(arrivalSolutionLine(donorRecords))
    expect(event).toMatchObject({ type: 'solution' })
    if (event?.type === 'solution') {
      expect(event.solutions[0]?.actions[0]?.donorRecords).toEqual(donorRecords)
    }
  })

  it('rejects a donor record without its total', () => {
    expect(() => parseInferenceStreamEvent(arrivalSolutionLine([{ recordId: 'given' }]))).toThrow(
      /invalid shape/i
    )
  })

  it('parses solution events with full held top-K', () => {
    const event = parseInferenceStreamEvent(
      JSON.stringify({
        type: 'solution',
        solutions: [
          {
            objectiveValue: 12,
            actions: [{ actionId: 'a1', label: 'Fighter', count: 2 }],
          },
        ],
      })
    )
    expect(event?.type).toBe('solution')
    if (event?.type === 'solution') {
      expect(event.solutions).toHaveLength(1)
    }
  })

  it('parses ship builds with null optional component ids', () => {
    const event = parseInferenceStreamEvent(
      JSON.stringify({
        type: 'solution',
        solutions: [
          {
            objectiveValue: 80,
            actions: [],
            shipBuilds: [
              {
                comboId: 'combo_60_4_none_none_0_0',
                label: 'Build Ruby Class Light Cruiser: 2x SuperStarDrive 4',
                count: 1,
                hullId: 60,
                engineId: 4,
                beamId: null,
                torpId: null,
                beamCount: 0,
                launcherCount: 0,
              },
            ],
          },
        ],
      })
    )
    expect(event?.type).toBe('solution')
  })

  it('parses complete events with stopped status', () => {
    const event = parseInferenceStreamEvent(
      JSON.stringify({
        type: 'complete',
        status: 'stopped',
        displayStatus: 'stopped',
        summary: 'Build inference halted',
        solutionCount: 0,
        isComplete: true,
      })
    )
    expect(event).toMatchObject({
      type: 'complete',
      status: 'stopped',
      isComplete: true,
    })
  })

  it('parses complete events with final held solutions', () => {
    const event = parseInferenceStreamEvent(
      JSON.stringify({
        type: 'complete',
        status: 'exact',
        displayStatus: 'success',
        summary: 'Best: built warship',
        solutionCount: 1,
        isComplete: true,
        solutions: [
          {
            objectiveValue: 20,
            actions: [{ actionId: 'a2', label: 'Warship', count: 1 }],
          },
        ],
      })
    )
    expect(event).toMatchObject({
      type: 'complete',
      status: 'exact',
      displayStatus: 'success',
      isComplete: true,
    })
    if (event?.type === 'complete') {
      expect(event.solutions).toHaveLength(1)
      expect(event.solutions?.[0]?.actions[0]?.actionId).toBe('a2')
    }
  })

  it('parses shipFirstFamily on mine-score residual complete solutions', () => {
    const event = parseInferenceStreamEvent(
      JSON.stringify({
        type: 'complete',
        status: 'mine_score_residual',
        displayStatus: 'mine_score_residual',
        summary: 'Mine-score leftover (10)',
        solutionCount: 1,
        isComplete: true,
        solutions: [
          {
            objectiveValue: -10,
            actions: [{ actionId: 'build_rush', label: 'Build Rush', count: 1 }],
            shipFirstFamily: 'ammo_top_up',
          },
        ],
        unexplainedMilitaryDelta2x: 20,
      })
    )
    expect(event?.type).toBe('complete')
    if (event?.type === 'complete') {
      expect(event.solutions?.[0]?.shipFirstFamily).toBe('ammo_top_up')
    }
  })

  it('parses complete events with leftover and empty placeholders', () => {
    const event = parseInferenceStreamEvent(
      JSON.stringify({
        type: 'complete',
        status: 'moderate_residual',
        displayStatus: 'moderate_residual',
        summary: 'Moderate military leftover (11)',
        solutionCount: 0,
        isComplete: true,
        solutions: [],
        placeholders: [],
        unexplainedMilitaryDelta2x: 22,
      })
    )
    expect(event).toMatchObject({
      type: 'complete',
      status: 'moderate_residual',
      solutionCount: 0,
      placeholders: [],
      unexplainedMilitaryDelta2x: 22,
    })
  })

  it('parses uncharacterized roster complete with bound leftover and lattice signatures', () => {
    const event = parseInferenceStreamEvent(
      JSON.stringify({
        type: 'complete',
        status: 'uncharacterized_roster',
        displayStatus: 'uncharacterized_roster',
        summary: 'Uncharacterized roster',
        solutionCount: 0,
        isComplete: true,
        solutions: [],
        leftover: { kind: 'unknown_loss_bound', lowerBound2x: 800 },
        placeholders: [{ id: 'placeholder_departure', shipClass: 'warship', count: 1 }],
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
      })
    )
    expect(event).toMatchObject({
      type: 'complete',
      displayStatus: 'uncharacterized_roster',
      leftover: { kind: 'unknown_loss_bound', lowerBound2x: 800 },
    })
    if (event?.type === 'complete') {
      expect(event.latticeSignatures).toHaveLength(1)
      expect(event.solutions).toEqual([])
    }
  })

  it.each([
    ['a populated list', [{ shipClass: 'warship', playerId: 5, maxCount: 1, sharedTotal: 1 }]],
    ['an empty list', []],
    ['no list', undefined],
  ])('keeps %s of departure receivers', (_label, departureReceivers) => {
    const event = parseInferenceStreamEvent(
      JSON.stringify({
        type: 'complete',
        status: 'exact',
        displayStatus: 'success',
        summary: 'Best: built warship',
        solutionCount: 0,
        isComplete: true,
        departureReceivers,
      })
    )
    expect(event).toMatchObject({ type: 'complete' })
    if (event?.type === 'complete') {
      expect(event.departureReceivers).toEqual(departureReceivers)
    }
  })

  it('rejects a departure receiver without a ship class', () => {
    expect(() =>
      parseInferenceStreamEvent(
        JSON.stringify({
          type: 'complete',
          status: 'exact',
          displayStatus: 'success',
          summary: 'Best: built warship',
          solutionCount: 0,
          isComplete: true,
          departureReceivers: [{ playerId: 5, maxCount: 1 }],
        })
      )
    ).toThrow(/invalid shape/i)
  })

  const donorLedgersLine = (donorLedgers?: unknown): string =>
    JSON.stringify({
      type: 'complete',
      status: 'exact',
      displayStatus: 'success',
      summary: 'Best: acquired warship',
      solutionCount: 0,
      isComplete: true,
      donorLedgers,
    })

  it.each([
    [
      'a populated list',
      [{ playerId: 3, status: 'partial', unpricedWarships: 2, inferredWarships: 1 }],
    ],
    ['an empty list', []],
    ['no list', undefined],
  ])('keeps %s of donor ledgers', (_label, donorLedgers) => {
    const event = parseInferenceStreamEvent(donorLedgersLine(donorLedgers))
    expect(event).toMatchObject({ type: 'complete' })
    if (event?.type === 'complete') {
      expect(event.donorLedgers).toEqual(donorLedgers)
    }
  })

  it('rejects a donor ledger with an unknown status', () => {
    const ledger = { playerId: 3, status: 'lost', unpricedWarships: 0, inferredWarships: 0 }
    expect(() => parseInferenceStreamEvent(donorLedgersLine([ledger]))).toThrow(/invalid shape/i)
  })

  it('rejects a bound leftover encoded as a point leftover', () => {
    expect(() =>
      parseInferenceStreamEvent(
        JSON.stringify({
          type: 'complete',
          status: 'uncharacterized_roster',
          displayStatus: 'uncharacterized_roster',
          summary: 'Uncharacterized roster',
          solutionCount: 0,
          isComplete: true,
          leftover: {
            kind: 'unknown_loss_bound',
            lowerBound2x: 800,
            unexplainedMilitaryDelta2x: 800,
          },
        })
      )
    ).toThrow(/invalid shape/i)
  })

  it('parses complete events with first-class fleet torp fields', () => {
    const event = parseInferenceStreamEvent(
      JSON.stringify({
        type: 'complete',
        status: 'exact',
        displayStatus: 'success',
        summary: 'Best: built warship',
        solutionCount: 1,
        isComplete: true,
        fleetTorpInputStatus: 'applied',
        fleetTorpOverlayBeliefSetTorpIds: [4, 8],
      })
    )
    expect(event).toMatchObject({
      type: 'complete',
      fleetTorpInputStatus: 'applied',
      fleetTorpOverlayBeliefSetTorpIds: [4, 8],
    })
  })

  it('parses a stored scoreboard paint without treating it as complete', () => {
    const event = parseInferenceStreamEvent(
      JSON.stringify({
        type: 'stored_row',
        playerId: 4,
        status: 'dead',
        displayStatus: 'skipped',
        summary: 'Player is dead',
        solutionCount: 0,
        isComplete: true,
        solutions: [],
        evidenceGaps: ['this_turn_scoreboard'],
      })
    )
    expect(event).toMatchObject({
      type: 'stored_row',
      displayStatus: 'skipped',
      evidenceGaps: ['this_turn_scoreboard'],
    })
  })

  it('rejects a stored row without its evidence gaps', () => {
    expect(() =>
      parseInferenceStreamEvent(
        JSON.stringify({
          type: 'stored_row',
          playerId: 4,
          status: 'exact',
          displayStatus: 'success',
          summary: 'Best build',
          solutionCount: 0,
          isComplete: true,
          solutions: [],
        })
      )
    ).toThrow(/invalid shape/i)
  })

  it('parses a complete with and without evidence gaps', () => {
    const base = {
      type: 'complete',
      status: 'exact',
      displayStatus: 'success',
      summary: 'Best build',
      solutionCount: 0,
      isComplete: true,
    }
    expect(parseInferenceStreamEvent(JSON.stringify(base))).not.toHaveProperty('evidenceGaps')
    expect(
      parseInferenceStreamEvent(JSON.stringify({ ...base, evidenceGaps: [] }))
    ).toMatchObject({ evidenceGaps: [] })
  })

  it('rejects an unknown evidence gap kind', () => {
    expect(() =>
      parseInferenceStreamEvent(
        JSON.stringify({
          type: 'complete',
          status: 'exact',
          displayStatus: 'success',
          summary: 'Best build',
          solutionCount: 0,
          isComplete: true,
          evidenceGaps: ['stale'],
        })
      )
    ).toThrow(/invalid shape/i)
  })

  it('parses global pause events', () => {
    const event = parseInferenceStreamEvent(
      JSON.stringify({
        type: 'globalPause',
        paused: true,
      })
    )
    expect(event).toMatchObject({ type: 'globalPause', paused: true })
  })

  it('rejects complete events without displayStatus', () => {
    expect(() =>
      parseInferenceStreamEvent(
        JSON.stringify({
          type: 'complete',
          status: 'dead',
          summary: 'Player is dead',
          solutionCount: 0,
          isComplete: true,
        })
      )
    ).toThrow(/invalid shape/i)
  })

  it('rejects unknown event types', () => {
    expect(() =>
      parseInferenceStreamEvent(JSON.stringify({ type: 'unknown' }))
    ).toThrow(/unknown event type/i)
  })
})
