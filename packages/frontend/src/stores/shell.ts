import { create } from 'zustand'
import { createJSONStorage, persist } from 'zustand/middleware'
import type { StellarCartographySettingsGates } from '../analytics/stellar-cartography/layers'
import { createLocalStorageOrMemoryStateStorage } from '../lib/browserPersistStorage'
import type { PerspectiveRow } from '../lib/gameInfoShell'
import { nextSelectedTurn } from '../shell/shellContext'

const shellPersistStorage = createLocalStorageOrMemoryStateStorage()

export const SHELL_STORAGE_KEY = 'planets-console-shell'
const SHELL_PERSIST_VERSION = 2

export type ShellViewMode = 'tabular' | 'map'

/** Snapshot from the last successful game-info refresh (turn maxima and player order). */
export type GameInfoShellContext = {
  /** `game.turn`: the last turn the host has run. */
  hostTurn: number
  /** Core's latest loadable turn per perspective slot (0 is the spectator). */
  latestTurnByPerspective: ReadonlyMap<number, number>
  perspectives: PerspectiveRow[]
  /** When false, only the login-matched perspective may be selected in the shell. */
  isGameFinished: boolean
  /** `game.name` / `settings.name` from last refresh; drives sector display labels. */
  sectorDisplayName: string | null
  /** NuHost settings gates for Stellar Cartography layer checkboxes. */
  stellarCartographyGates: StellarCartographySettingsGates
  /** When set, Homeworld locator is inactive (catalog greyed + hint). */
  homeworldInactiveReason: string | null
  /** When set, Minefields analytic is inactive (catalog greyed + hint). */
  minefieldsInactiveReason?: string | null
}

type ShellState = {
  selectedGameId: string | null
  gameInfoContext: GameInfoShellContext | null
  /** Viewed turn; may exceed the viewpoint's turn maximum for future prediction. */
  selectedTurn: number | null
  /** When set, overrides login-based default for the viewpoint control (1-based slot; 0 spectator). */
  perspectiveOverrideOrdinal: number | null
  /** Last game id used for turn/perspective reset heuristics on refresh. */
  lastShellGameId: string | null
  /** Game loaded from storage without login; turn ensure may skip credentials. */
  storageOnlyLoad: boolean
  /** Perspective slots with stored turn data for the current storage-only session. */
  storageAvailablePerspectives: number[] | null
  viewMode: ShellViewMode
  setSelectedTurn: (turn: number | null) => void
  setPerspectiveOverrideOrdinal: (ordinal: number | null) => void
  resetPerspectiveOverride: () => void
  setViewMode: (mode: ShellViewMode) => void
  setStorageAvailablePerspectives: (perspectives: number[] | null) => void
  clearStorageOnlyLoad: () => void
  /**
   * Apply game-info refresh success: updates context, turn, and override rules.
   * Returns how the turns the shell can show changed, classified before the write.
   */
  applyGameInfoRefresh: (
    gameId: string,
    ctx: GameInfoShellContext,
    options?: ApplyGameInfoRefreshOptions
  ) => GameInfoChange
}

export type ApplyGameInfoRefreshOptions = {
  perspectiveOverrideOrdinal?: number | null
  storageOnlyLoad?: boolean
  storageAvailablePerspectives?: number[] | null
}

/**
 * How a game-info write changed the turns the shell can show:
 * - `unchanged`: same game, same host turn and per-perspective latest turns;
 * - `game-switched`: the shell moved to another game;
 * - `turns-changed`: same game, but the host turn or a latest turn changed (or no snapshot was held).
 */
export type GameInfoChange = 'unchanged' | 'game-switched' | 'turns-changed'

function haveSameLatestTurns(
  previous: ReadonlyMap<number, number>,
  next: ReadonlyMap<number, number>
): boolean {
  return (
    previous.size === next.size &&
    [...next].every(([perspective, turn]) => previous.get(perspective) === turn)
  )
}

/** Classify a game-info write against the shell state it replaces. */
function classifyGameInfoChange(
  previousGameId: string | null,
  previous: GameInfoShellContext | null,
  gameId: string,
  next: GameInfoShellContext
): GameInfoChange {
  if (previousGameId !== gameId) return 'game-switched'
  if (
    previous == null ||
    previous.hostTurn !== next.hostTurn ||
    !haveSameLatestTurns(previous.latestTurnByPerspective, next.latestTurnByPerspective)
  ) {
    return 'turns-changed'
  }
  return 'unchanged'
}

export const useShellStore = create<ShellState>()(
  persist(
    (set, get) => ({
      selectedGameId: null,
      gameInfoContext: null,
      selectedTurn: null,
      perspectiveOverrideOrdinal: null,
      lastShellGameId: null,
      storageOnlyLoad: false,
      storageAvailablePerspectives: null,
      viewMode: 'map',
      setSelectedTurn: (turn) => set({ selectedTurn: turn }),
      setPerspectiveOverrideOrdinal: (ordinal) => set({ perspectiveOverrideOrdinal: ordinal }),
      resetPerspectiveOverride: () => set({ perspectiveOverrideOrdinal: null }),
      setViewMode: (viewMode) => set({ viewMode }),
      setStorageAvailablePerspectives: (perspectives) =>
        set({ storageAvailablePerspectives: perspectives }),
      clearStorageOnlyLoad: () =>
        set({ storageOnlyLoad: false, storageAvailablePerspectives: null }),
      applyGameInfoRefresh: (gameId, ctx, options) => {
        const prevGameId = get().lastShellGameId
        const change = classifyGameInfoChange(prevGameId, get().gameInfoContext, gameId, ctx)
        const isGameSwitch = change === 'game-switched'
        const overrideFromOptions = options?.perspectiveOverrideOrdinal

        if (isGameSwitch) {
          set({ perspectiveOverrideOrdinal: overrideFromOptions ?? null })
        } else if (overrideFromOptions !== undefined) {
          set({ perspectiveOverrideOrdinal: overrideFromOptions })
        } else {
          const ordinals = new Set(ctx.perspectives.map((p) => p.ordinal))
          set((s) => ({
            perspectiveOverrideOrdinal:
              s.perspectiveOverrideOrdinal != null &&
              ordinals.has(s.perspectiveOverrideOrdinal)
                ? s.perspectiveOverrideOrdinal
                : null,
          }))
        }

        // Viewpoints resolve in the shell, not here, so the store reports only a game switch.
        const selectedTurn = nextSelectedTurn(get().selectedTurn, {
          isGameSwitch,
          previousViewpoint: null,
          viewpoint: null,
        })

        const storageOnlyLoad = options?.storageOnlyLoad ?? false

        set({
          selectedGameId: gameId,
          gameInfoContext: ctx,
          selectedTurn,
          lastShellGameId: gameId,
          storageOnlyLoad,
          storageAvailablePerspectives: storageOnlyLoad
            ? (options?.storageAvailablePerspectives ?? null)
            : null,
        })
        return change
      },
    }),
    {
      name: SHELL_STORAGE_KEY,
      version: SHELL_PERSIST_VERSION,
      storage: createJSONStorage(() => shellPersistStorage),
      migrate: (persisted) => {
        const state = (persisted as { state?: Record<string, unknown> })?.state ?? {}
        const { perspectiveOverrideName: _legacy, ...rest } = state
        return {
          ...(persisted as object),
          state: {
            ...rest,
            perspectiveOverrideOrdinal: null,
          },
        }
      },
      partialize: (state) => ({
        selectedGameId: state.selectedGameId,
        selectedTurn: state.selectedTurn,
        perspectiveOverrideOrdinal: state.perspectiveOverrideOrdinal,
        lastShellGameId: state.lastShellGameId,
        viewMode: state.viewMode,
      }),
    }
  )
)
