import { describe, expect, it } from 'vitest'
import { ionStormStrokeColor } from '../../lib/cartography/stellarCartographyTheme'
import { DEFAULT_VISIBILITY_KIND_COLORS } from './kinds'

describe('DEFAULT_VISIBILITY_KIND_COLORS', () => {
  it('uses no color twice, and none that an ion storm is drawn in', () => {
    const kindColors = Object.values(DEFAULT_VISIBILITY_KIND_COLORS)
    const stormColors = [1, 2, 3, 4, 5].map(ionStormStrokeColor)

    expect(new Set(kindColors).size).toBe(kindColors.length)
    expect(kindColors.filter((color) => stormColors.includes(color))).toEqual([])
  })
})
