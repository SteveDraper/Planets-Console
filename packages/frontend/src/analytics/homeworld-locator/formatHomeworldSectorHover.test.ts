import { describe, expect, it } from 'vitest'
import type { MapRegionOverlay } from '../../api/mapRegionOverlayTypes'
import { perspectiveRow } from '../../lib/perspectiveRowTestFixtures'
import { playerNamesFrom } from '../../lib/playerNames'
import { formatHomeworldSectorHoverLine } from './formatHomeworldSectorHover'
import { HOMEWORLD_SECTOR_KIND } from './homeworldSectorIndex'

function sector(overrides: Partial<MapRegionOverlay> = {}): MapRegionOverlay {
  return {
    kind: HOMEWORLD_SECTOR_KIND,
    id: 'homeworld-sector-0',
    fillColor: '#f97316',
    fillOpacity: 0,
    geometry: {
      type: 'boundary',
      vertices: [
        { x: 200, y: 0 },
        { x: 0, y: 200 },
        { x: 0, y: 100 },
        { x: 100, y: 0 },
      ],
      edges: [
        { type: 'arc', centerX: 0, centerY: 0, clockwise: false },
        { type: 'line' },
        { type: 'arc', centerX: 0, centerY: 0, clockwise: true },
        { type: 'line' },
      ],
    },
    isPinned: false,
    status: 'ok',
    candidateCount: 0,
    ...overrides,
  }
}

// Player ids differ from slots, so reading a slot as a player id gives a wrong name.
const roster = [
  perspectiveRow(1, 'koshling', { playerId: 3, raceAdjective: 'Lizard' }),
  perspectiveRow(3, 'alice', { playerId: 5, raceAdjective: 'Fed' }),
  perspectiveRow(5, 'bob', { playerId: 1, raceAdjective: 'Rebel' }),
]

function hoverLine(overlay: MapRegionOverlay): string | null {
  return formatHomeworldSectorHoverLine(overlay, roster, playerNamesFrom(roster, null, null))
}

describe('formatHomeworldSectorHoverLine', () => {
  it('formats incomplete scan and plural candidates', () => {
    expect(
      hoverLine(
        sector({ status: 'incomplete', candidateCount: 2 })
      )
    ).toBe('incomplete scan · 2 candidate homeworlds')
  })

  it('formats error as no candidates', () => {
    expect(
      hoverLine(sector({ status: 'error', candidateCount: 0 }))
    ).toBe('no candidates')
  })

  it('formats unique ownership evidence owner', () => {
    expect(
      hoverLine(
        sector({
          isPinned: true,
          candidateCount: 2,
          possibleOwners: [
            {
              ownerSlot: 3,
              provenanceKinds: ['ship_travel_envelope'],
              provenanceKindCounts: {
                ship_travel_envelope: 2,
                nearby_planet_ownership: 0,
              },
            },
          ],
        })
      )
    ).toBe(
      'player: alice (Fed) · ' +
        'definite (ship observations: 2, planet observations: 0) · ' +
        '2 candidate homeworlds'
    )
  })

  it('formats ambiguous ownership evidence owners', () => {
    expect(
      hoverLine(
        sector({
          candidateCount: 3,
          possibleOwners: [
            {
              ownerSlot: 2,
              provenanceKinds: ['nearby_planet_ownership'],
              provenanceKindCounts: { nearby_planet_ownership: 1 },
            },
            {
              ownerSlot: 5,
              provenanceKinds: ['preferred_candidate_ownership'],
              provenanceKindCounts: { preferred_candidate_ownership: 1 },
            },
          ],
        })
      )
    ).toBe(
      'ambiguous · homeworld owners: slot 2 · ' +
        'inferred (ship observations: 0, planet observations: 1), ' +
        'bob (Rebel) · ' +
        'inferred (ship observations: 0, planet observations: 1) · ' +
        '3 candidate homeworlds'
    )
  })

  it('ignores sector ownershipWinningStrength for ambiguous contenders', () => {
    expect(
      hoverLine(
        sector({
          candidateCount: 2,
          ownershipWinningStrength: 'strong',
          possibleOwners: [
            {
              ownerSlot: 2,
              provenanceKinds: ['nearby_planet_ownership'],
              provenanceKindCounts: { nearby_planet_ownership: 1 },
            },
            {
              ownerSlot: 5,
              provenanceKinds: ['preferred_candidate_ownership'],
              provenanceKindCounts: { preferred_candidate_ownership: 1 },
            },
          ],
        })
      )
    ).toBe(
      'ambiguous · homeworld owners: slot 2 · ' +
        'inferred (ship observations: 0, planet observations: 1), ' +
        'bob (Rebel) · ' +
        'inferred (ship observations: 0, planet observations: 1) · ' +
        '2 candidate homeworlds'
    )
  })

  it('does not label ambiguous ship-envelope contenders definite without ownershipWinningStrength', () => {
    expect(
      hoverLine(
        sector({
          candidateCount: 2,
          possibleOwners: [
            {
              ownerSlot: 3,
              provenanceKinds: ['ship_travel_envelope'],
              provenanceKindCounts: {
                ship_travel_envelope: 2,
                nearby_planet_ownership: 0,
              },
            },
            {
              ownerSlot: 5,
              provenanceKinds: ['ship_travel_envelope'],
              provenanceKindCounts: {
                ship_travel_envelope: 1,
                nearby_planet_ownership: 0,
              },
            },
          ],
        })
      )
    ).toBe(
      'ambiguous · homeworld owners: alice (Fed) · ' +
        'inferred (ship observations: 2, planet observations: 0), ' +
        'bob (Rebel) · ' +
        'inferred (ship observations: 1, planet observations: 0) · ' +
        '2 candidate homeworlds'
    )
  })

  it('applies ownershipWinningStrength for a unique owner', () => {
    expect(
      hoverLine(
        sector({
          isPinned: true,
          candidateCount: 1,
          ownershipWinningStrength: 'strong',
          possibleOwners: [
            {
              ownerSlot: 3,
              provenanceKinds: ['preferred_candidate_ownership'],
              provenanceKindCounts: { preferred_candidate_ownership: 1 },
            },
          ],
        })
      )
    ).toBe(
      'player: alice (Fed) · ' +
        'definite (ship observations: 0, planet observations: 1) · ' +
        '1 candidate homeworld'
    )
  })

  it('names a pinned sector from its single possible owner', () => {
    expect(
      hoverLine(
        sector({
          isPinned: true,
          candidateCount: 1,
          possibleOwners: [
            {
              ownerSlot: 1,
              provenanceKinds: ['ship_travel_envelope'],
              provenanceKindCounts: {
                ship_travel_envelope: 2,
                nearby_planet_ownership: 0,
              },
            },
          ],
        })
      )
    ).toBe(
      'player: koshling (Lizard) · ' +
        'definite (ship observations: 2, planet observations: 0) · ' +
        '1 candidate homeworld'
    )
  })

  it('returns null for non-homeworld kinds', () => {
    expect(
      hoverLine(sector({ kind: 'visibility-ship-scan' }))
    ).toBeNull()
  })
})
