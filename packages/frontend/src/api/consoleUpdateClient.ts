import { bffRequest } from './bff'
import { throwBffHttpErrorFromResponse } from './bffHttpError'
import type { components, paths } from './schema-console-update'

/** Outcome of one update check, told apart by `status`. */
export type ConsoleUpdateCheck =
  paths['/console-update/check']['get']['responses'][200]['content']['application/json']

/** Where the server's one update is, told apart by `status`. */
export type ConsoleUpdateState =
  paths['/console-update/state']['get']['responses'][200]['content']['application/json']

export type ConsoleUpdateFailureReason = components['schemas']['ConsoleUpdateFailureReason']

type StartConsoleUpdateBody = components['schemas']['StartConsoleUpdateBody']

async function requestConsoleUpdate(
  route: keyof paths,
  init?: RequestInit & { method: 'POST' }
): Promise<Response> {
  const path = `/bff${route}`
  const endpointLabel = `${init?.method ?? 'GET'} ${path}`
  const r = await bffRequest({ path, gameId: null }, init, endpointLabel)
  if (!r.ok) {
    await throwBffHttpErrorFromResponse(r, endpointLabel)
  }
  return r
}

/** Ask the server to look up the latest release on GitHub. Every call makes it ask again. */
export async function checkForConsoleUpdate(): Promise<ConsoleUpdateCheck> {
  const r = await requestConsoleUpdate('/console-update/check')
  return r.json()
}

/** Read the update state. Makes no request to GitHub. */
export async function fetchConsoleUpdateState(): Promise<ConsoleUpdateState> {
  const r = await requestConsoleUpdate('/console-update/state')
  return r.json()
}

/**
 * Download and prepare a version, or join the update under way. Fails with 409 when the last
 * check did not offer that version.
 */
export async function startConsoleUpdate(version: string): Promise<ConsoleUpdateState> {
  const body: StartConsoleUpdateBody = { version }
  const r = await requestConsoleUpdate('/console-update/start', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  return r.json()
}

/** Abandon a download or preparation. */
export async function cancelConsoleUpdate(): Promise<ConsoleUpdateState> {
  const r = await requestConsoleUpdate('/console-update/cancel', { method: 'POST' })
  return r.json()
}

/** Clear a failure, so that an update can be started again. */
export async function dismissConsoleUpdateFailure(): Promise<ConsoleUpdateState> {
  const r = await requestConsoleUpdate('/console-update/dismiss', { method: 'POST' })
  return r.json()
}

/** Restart the console into the prepared version. */
export async function restartIntoConsoleUpdate(): Promise<ConsoleUpdateState> {
  const r = await requestConsoleUpdate('/console-update/restart', { method: 'POST' })
  return r.json()
}
