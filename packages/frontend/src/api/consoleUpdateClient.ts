import { bffRequest } from './bff'
import { throwBffHttpErrorFromResponse } from './bffHttpError'
import type { paths } from './schema-console-update'

/** Outcome of one update check, told apart by `status`. */
export type ConsoleUpdateCheck =
  paths['/console-update/check']['get']['responses'][200]['content']['application/json']

/** Ask the server to look up the latest release on GitHub. Every call makes it ask again. */
export async function checkForConsoleUpdate(): Promise<ConsoleUpdateCheck> {
  const path = '/bff/console-update/check'
  const endpointLabel = `GET ${path}`
  const r = await bffRequest({ path, gameId: null }, undefined, endpointLabel)
  if (!r.ok) {
    await throwBffHttpErrorFromResponse(r, endpointLabel)
  }
  return r.json()
}
