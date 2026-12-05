import { describe, expect, it } from 'vitest'
import { turnContentFingerprintFromPayload } from './turnContentFingerprint'

const turnContent = { settings: { turn: 5 }, planets: [{ id: 1, ownerid: 2 }] }

describe('turnContentFingerprintFromPayload', () => {
  it('is equal for equal turn content', () => {
    expect(turnContentFingerprintFromPayload(turnContent)).toBe(
      turnContentFingerprintFromPayload(structuredClone(turnContent))
    )
  })

  it('moves when the turn content changes', () => {
    const rewritten = { settings: { turn: 5 }, planets: [{ id: 1, ownerid: 3 }] }
    expect(turnContentFingerprintFromPayload(rewritten)).not.toBe(
      turnContentFingerprintFromPayload(turnContent)
    )
  })

  it('ignores the request diagnostics tree', () => {
    expect(
      turnContentFingerprintFromPayload({ ...turnContent, diagnostics: { totalMs: 12 } })
    ).toBe(turnContentFingerprintFromPayload(turnContent))
  })
})
