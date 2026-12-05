/**
 * Fingerprint of the turn content in a turn-ensure payload: equal for equal stored content, and
 * different (barring a 53-bit hash collision) once the stored turn is rewritten. The request
 * diagnostics tree is left out because it differs on every response.
 */
export function turnContentFingerprintFromPayload(payload: unknown): string {
  const turnContent =
    payload != null && typeof payload === 'object' && 'diagnostics' in payload
      ? { ...payload, diagnostics: undefined }
      : payload
  return hashText53(JSON.stringify(turnContent) ?? '').toString(36)
}

/** cyrb53: a fast, well-mixed 53-bit string hash (not cryptographic). */
function hashText53(text: string): number {
  let h1 = 0xdeadbeef
  let h2 = 0x41c6ce57
  for (let index = 0; index < text.length; index++) {
    const code = text.charCodeAt(index)
    h1 = Math.imul(h1 ^ code, 2654435761)
    h2 = Math.imul(h2 ^ code, 1597334677)
  }
  h1 = Math.imul(h1 ^ (h1 >>> 16), 2246822507)
  h1 ^= Math.imul(h2 ^ (h2 >>> 13), 3266489909)
  h2 = Math.imul(h2 ^ (h2 >>> 16), 2246822507)
  h2 ^= Math.imul(h1 ^ (h1 >>> 13), 3266489909)
  return 4294967296 * (2097151 & h2) + (h1 >>> 0)
}
