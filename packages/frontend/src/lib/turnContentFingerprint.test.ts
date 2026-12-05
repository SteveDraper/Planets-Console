import { describe, expect, it } from 'vitest'
import { playerFixture, turnEnsureResponseFixture } from './gameInfoTestFixtures'
import { turnContentFingerprint } from './turnContentFingerprint'

const turnContent = turnEnsureResponseFixture({ players: [playerFixture({ id: 1 })] })

describe('turnContentFingerprint', () => {
  it('is equal for equal turn content', () => {
    expect(turnContentFingerprint(turnContent)).toBe(
      turnContentFingerprint(structuredClone(turnContent))
    )
  })

  it('moves when the turn content changes', () => {
    const rewritten = turnEnsureResponseFixture({ players: [playerFixture({ id: 2 })] })
    expect(turnContentFingerprint(rewritten)).not.toBe(turnContentFingerprint(turnContent))
  })

  it('ignores the request diagnostics tree', () => {
    expect(turnContentFingerprint({ ...turnContent, diagnostics: { totalMs: 12 } })).toBe(
      turnContentFingerprint(turnContent)
    )
  })
})
