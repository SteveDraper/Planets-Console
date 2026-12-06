import { describe, expect, it } from 'vitest'
import {
  fleetTableStreamEventSchema,
  formatFleetTableStreamValidationError,
} from './fleetTableStreamEventSchema'
import { parseFleetTableStreamEvent } from './parseFleetTableStreamEvent'

describe('parseFleetTableStreamEvent', () => {
  it('parses ledger_updated events', () => {
    const event = parseFleetTableStreamEvent(
      JSON.stringify({
        type: 'ledger_updated',
        playerId: 8,
        replacesTurnLoad: false,
        ledger: {
          playerId: 8,
          playerName: 'Alice',
          records: [],
        },
      })
    )

    expect(event?.type).toBe('ledger_updated')
  })

  it('parses ledger_updated events with core evidence events stripped on the wire', () => {
    const event = parseFleetTableStreamEvent(
      JSON.stringify({
        type: 'ledger_updated',
        playerId: 8,
        replacesTurnLoad: false,
        ledger: {
          playerId: 8,
          playerName: 'Alice',
          records: [
            {
              recordId: 'rec-1',
              disposition: 'active',
              qualifiers: {},
              fields: {
                shipId: { kind: 'bounded', operator: 'lte', value: 100 },
                hull: { kind: 'unknown' },
                engine: { kind: 'unknown' },
                beams: { kind: 'unknown' },
                launchers: { kind: 'unknown' },
                builtTurn: { kind: 'unknown' },
                location: { kind: 'unknown' },
              },
              buildOptionSets: [],
            },
          ],
        },
      })
    )

    expect(event?.type).toBe('ledger_updated')
  })

  it('parses ledger_updated records that include militaryEstimate2x', () => {
    const event = parseFleetTableStreamEvent(
      JSON.stringify({
        type: 'ledger_updated',
        playerId: 8,
        replacesTurnLoad: false,
        ledger: {
          playerId: 8,
          playerName: 'Alice',
          records: [
            {
              recordId: 'rec-1',
              disposition: 'active',
              qualifiers: {},
              fields: {
                shipId: { kind: 'bounded', operator: 'lte', value: 100 },
                hull: { kind: 'unknown' },
                engine: { kind: 'unknown' },
                beams: { kind: 'unknown' },
                launchers: { kind: 'unknown' },
                builtTurn: { kind: 'unknown' },
                location: { kind: 'unknown' },
              },
              buildOptionSets: [],
              militaryEstimate2x: 84,
            },
          ],
        },
      })
    )

    expect(event?.type).toBe('ledger_updated')
    if (event?.type === 'ledger_updated') {
      expect(event.ledger.records[0]!.militaryEstimate2x).toBe(84)
    }
  })

  it('parses record_refined events that include militaryEstimate2x', () => {
    const event = parseFleetTableStreamEvent(
      JSON.stringify({
        type: 'record_refined',
        playerId: 8,
        record: {
          recordId: 'rec-1',
          disposition: 'active',
          qualifiers: {},
          fields: {
            shipId: { kind: 'bounded', operator: 'lte', value: 100 },
            hull: { kind: 'unknown' },
            engine: { kind: 'unknown' },
            beams: { kind: 'unknown' },
            launchers: { kind: 'unknown' },
            builtTurn: { kind: 'unknown' },
            location: { kind: 'unknown' },
          },
          buildOptionSets: [],
          militaryEstimate2x: 12,
        },
      })
    )

    expect(event?.type).toBe('record_refined')
    if (event?.type === 'record_refined') {
      expect(event.record.militaryEstimate2x).toBe(12)
    }
  })

  it('rejects ledger_updated records that still carry core-only evidence events', () => {
    expect(() =>
      parseFleetTableStreamEvent(
        JSON.stringify({
          type: 'ledger_updated',
          playerId: 8,
          replacesTurnLoad: false,
          ledger: {
            playerId: 8,
            playerName: 'Alice',
            records: [
              {
                recordId: 'rec-1',
                disposition: 'active',
                qualifiers: {},
                fields: {
                  shipId: { kind: 'bounded', operator: 'lte', value: 100 },
                  hull: { kind: 'unknown' },
                  engine: { kind: 'unknown' },
                  beams: { kind: 'unknown' },
                  launchers: { kind: 'unknown' },
                  builtTurn: { kind: 'unknown' },
                  location: { kind: 'unknown' },
                },
                buildOptionSets: [],
                events: [{ kind: 'scoreboard_ingest', turn: 4 }],
              },
            ],
          },
        })
      )
    ).toThrow(/invalid shape/i)
  })

  it('rejects unknown event types', () => {
    expect(() =>
      parseFleetTableStreamEvent(JSON.stringify({ type: 'unknown', playerId: 8 }))
    ).toThrow(/unknown event type/i)
  })

  describe('evidence gaps on stored ledger paints', () => {
    const ledger = { playerId: 8, playerName: 'Alice', records: [] }

    it.each([
      [
        'a host-turn save with its gaps',
        {
          type: 'ledger_updated',
          playerId: 8,
          replacesTurnLoad: true,
          evidenceGaps: ['prior_fleet_incomplete'],
          ledger,
        },
      ],
      [
        'a stored ledger paint with no gaps',
        { type: 'roster_paint', playerId: 8, paint: 'ledger', evidenceGaps: [], ledger },
      ],
      [
        'an earlier-leg ledger without gaps',
        { type: 'ledger_updated', playerId: 8, replacesTurnLoad: false, ledger },
      ],
      [
        'a sightings paint without gaps',
        { type: 'roster_paint', playerId: 8, paint: 'sightings', ledger },
      ],
    ])('accepts %s', (_name, event) => {
      expect(fleetTableStreamEventSchema.safeParse(event).success).toBe(true)
    })

    it.each([
      [
        'a host-turn save without gaps',
        { type: 'ledger_updated', playerId: 8, replacesTurnLoad: true, ledger },
      ],
      [
        'a stored ledger paint without gaps',
        { type: 'roster_paint', playerId: 8, paint: 'ledger', ledger },
      ],
      [
        'an earlier-leg ledger with gaps',
        { type: 'ledger_updated', playerId: 8, replacesTurnLoad: false, evidenceGaps: [], ledger },
      ],
      [
        'a sightings paint with gaps',
        { type: 'roster_paint', playerId: 8, paint: 'sightings', evidenceGaps: [], ledger },
      ],
      [
        'a ledger_updated without replacesTurnLoad',
        { type: 'ledger_updated', playerId: 8, ledger },
      ],
      [
        'an unknown gap kind',
        { type: 'roster_paint', playerId: 8, paint: 'ledger', evidenceGaps: ['stale'], ledger },
      ],
    ])('rejects %s', (_name, event) => {
      expect(fleetTableStreamEventSchema.safeParse(event).success).toBe(false)
    })

    it('names the missing gaps in the parse error path', () => {
      const result = fleetTableStreamEventSchema.safeParse({
        type: 'roster_paint',
        playerId: 8,
        paint: 'ledger',
        ledger,
      })
      expect(result.success).toBe(false)
      if (!result.success) {
        expect(result.error.issues[0]?.path).toEqual(['evidenceGaps'])
      }
    })
  })

  it('formats validation errors consistently', () => {
    const result = fleetTableStreamEventSchema.safeParse({ type: 'bogus' })
    expect(result.success).toBe(false)
    if (!result.success) {
      expect(formatFleetTableStreamValidationError(result.error)).toMatch(/unknown event type/i)
    }
  })
})
