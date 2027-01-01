import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fetchAnalyticMapWire } from '../../api/bff'
import { sampleScope } from '../../lib/mapAnalyticQueryTestFixtures'
import { fetchVisibilityHistoryMap, fetchVisibilityMap } from './api'

vi.mock('../../api/bff', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/bff')>()),
  fetchAnalyticMapWire: vi.fn(),
}))

const wire = { analyticId: 'visibility', nodes: [], edges: [], regionOverlays: [] }

describe('fetchVisibilityMap', () => {
  beforeEach(() => {
    vi.mocked(fetchAnalyticMapWire).mockReset()
  })

  it('returns the map shape with the available kinds', async () => {
    vi.mocked(fetchAnalyticMapWire).mockResolvedValue({
      ...wire,
      availableRegionKinds: ['ship-scan', 'wormhole-scan'],
    })

    await expect(fetchVisibilityMap(sampleScope)).resolves.toEqual({
      ...wire,
      availableRegionKinds: ['ship-scan', 'wormhole-scan'],
    })
    expect(fetchAnalyticMapWire).toHaveBeenCalledWith('visibility', sampleScope)
  })

  it.each([
    ['is missing', wire],
    ['names an unknown kind', { ...wire, availableRegionKinds: ['unknown'] }],
  ])('rejects a response whose availableRegionKinds %s', async (_case, response) => {
    vi.mocked(fetchAnalyticMapWire).mockResolvedValue(response)

    await expect(fetchVisibilityMap(sampleScope)).rejects.toThrow('availableRegionKinds')
  })
})

describe('fetchVisibilityHistoryMap', () => {
  it('requests the history analytic and passes on the abort signal', async () => {
    const history = { analyticId: 'visibility-history', nodes: [], edges: [], regionOverlays: [] }
    vi.mocked(fetchAnalyticMapWire).mockReset().mockResolvedValue(history)
    const { signal } = new AbortController()

    await expect(fetchVisibilityHistoryMap(sampleScope, signal)).resolves.toEqual(history)
    expect(fetchAnalyticMapWire).toHaveBeenCalledWith('visibility-history', sampleScope, signal)
  })
})
