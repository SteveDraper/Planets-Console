import type { PlayerNames } from '../../lib/playerNames'
import type { TeamInformationTeam } from './wireSchema'

export type TeamInformationLegendRow = {
  leagueTeamId: number
  fillColor: string
  fillPattern: TeamInformationTeam['fillPattern']
  /** Resolved directory name. Null when the directory has no usable name. */
  name: string | null
  memberNames: string[]
}

function directoryName(
  namesByLeagueTeamId: ReadonlyMap<number, string | null>,
  leagueTeamId: number
): string | null {
  const raw = namesByLeagueTeamId.get(leagueTeamId)
  if (raw == null) return null
  const trimmed = raw.trim()
  return trimmed.length > 0 ? trimmed : null
}

/** Visible legend text: directory name, or the numeric id when that name is unresolved. */
export function teamInformationLegendText(
  row: Pick<TeamInformationLegendRow, 'leagueTeamId' | 'name'>
): string {
  return row.name ?? String(row.leagueTeamId)
}

/** Same label as the legend row, resolved from the league team directory. */
export function teamInformationLegendLabel(
  leagueTeamId: number,
  namesByLeagueTeamId: ReadonlyMap<number, string | null>
): string {
  return teamInformationLegendText({
    leagueTeamId,
    name: directoryName(namesByLeagueTeamId, leagueTeamId),
  })
}

/** Legend hover text: member names. Undefined when the team has no members. */
export function teamInformationLegendHoverTitle(
  memberNames: readonly string[]
): string | undefined {
  if (memberNames.length === 0) return undefined
  return memberNames.join(', ')
}

/**
 * Legend rows from the map ``teams`` payload.
 * ``name`` comes from the league team directory. ``memberNames`` feed the legend hover text
 * (``teamInformationLegendHoverTitle``) and are not drawn as row text.
 */
export function teamInformationLegendRows(
  teams: readonly TeamInformationTeam[],
  playerNames: PlayerNames,
  namesByLeagueTeamId: ReadonlyMap<number, string | null>
): TeamInformationLegendRow[] {
  return teams.map((team) => ({
    leagueTeamId: team.leagueTeamId,
    fillColor: team.fillColor,
    fillPattern: team.fillPattern,
    name: directoryName(namesByLeagueTeamId, team.leagueTeamId),
    memberNames: team.playerIds.map((playerId) => playerNames.short(playerId)),
  }))
}
