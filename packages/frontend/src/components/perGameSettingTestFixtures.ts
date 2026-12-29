type HeldCall<T> = { resolve: (value: T) => void; reject: (error: Error) => void }

/** Each call waits for its own release, so a test decides when and in what order they end. */
export function holdCalls<T>(mock: {
  mockImplementation(implementation: () => Promise<T>): unknown
}): HeldCall<T>[] {
  const calls: HeldCall<T>[] = []
  mock.mockImplementation(
    () => new Promise<T>((resolve, reject) => calls.push({ resolve, reject }))
  )
  return calls
}
