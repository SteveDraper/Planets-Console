import { skipToken, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import type { PerGameSettingSpec } from '../api/perGameSettingsClient'
import { errorDetailFromUnknown } from '../lib/queryRetry'

export type PerGameSetting<T> = {
  /** The value the server holds; undefined until a read succeeds. */
  savedValue: T | undefined
  /** True once the first read has succeeded or failed. */
  isFetched: boolean
}

export type PerGameSettingEditor<T> = PerGameSetting<T> & {
  /** The latest chosen value during a save, otherwise the saved one. */
  shownValue: T | undefined
  canEdit: boolean
  error: string | null
  save: (value: T) => void
}

function perGameSettingKey<T>(spec: PerGameSettingSpec<T>, gameId: string | null) {
  return [spec.queryKeyName, gameId ?? ''] as const
}

/** Without a game nothing is read, so the query never succeeds. */
function usePerGameSettingQuery<T>(spec: PerGameSettingSpec<T>, gameId: string | null) {
  return useQuery({
    queryKey: perGameSettingKey(spec, gameId),
    queryFn: gameId ? () => spec.fetch(gameId) : skipToken,
  })
}

/** Reads one per-game setting. */
export function usePerGameSetting<T>(
  spec: PerGameSettingSpec<T>,
  gameId: string | null
): PerGameSetting<T> {
  const { data, isFetched } = usePerGameSettingQuery(spec, gameId)
  return { savedValue: data, isFetched }
}

/**
 * Reads and saves one per-game setting for a control that stays enabled during a save. Saves run in
 * the order they were made, so the last choice wins.
 */
export function usePerGameSettingEditor<T>(
  spec: PerGameSettingSpec<T>,
  gameId: string | null
): PerGameSettingEditor<T> {
  const queryClient = useQueryClient()
  const query = usePerGameSettingQuery(spec, gameId)
  const settingKey = perGameSettingKey(spec, gameId)
  const mutation = useMutation({
    // Keyed by game, so a change of game drops the pending value and error from view and leaves
    // saves already made bound to their own game.
    mutationKey: settingKey,
    scope: { id: settingKey.join('/') },
    mutationFn: (value: T) => spec.save(gameId ?? '', value),
    onSuccess: async (savedValue) => {
      // A read sent before the save could still answer with the old value.
      await queryClient.cancelQueries({ queryKey: settingKey })
      queryClient.setQueryData(settingKey, savedValue)
    },
  })
  const canEdit = query.isSuccess
  const failure = query.error ?? mutation.error

  return {
    savedValue: query.data,
    isFetched: query.isFetched,
    shownValue: mutation.isPending ? mutation.variables : query.data,
    canEdit,
    error: failure == null ? null : errorDetailFromUnknown(failure),
    save: (value) => {
      if (canEdit) mutation.mutate(value)
    },
  }
}
