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

/**
 * Ticket for one game-info fetch that will feed `applyGameInfoRefresh`. Take it before the fetch
 * starts, from `startGameSelection` when the user (or startup) picks the game, otherwise from
 * `startGameInfoFetch`. The store drops a write for any game other than the target game, and
 * orders writes for a game by fetch start, dropping one that started before the latest applied.
 */
class GameInfoFetchTicket {
  readonly gameId: string
  readonly #sequence: number

  constructor(gameId: string, sequence: number) {
    this.gameId = gameId
    this.#sequence = sequence
  }

  /** Whether this fetch, for the same game, started before `other`. */
  isSupersededBy(other: GameInfoFetchTicket): boolean {
    return this.gameId === other.gameId && this.#sequence < other.#sequence
  }
}

export type { GameInfoFetchTicket }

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
  /** Sequence handed to the next `startGameInfoFetch` ticket. */
  nextGameInfoFetchSequence: number
  /** Ticket of the last game-info write applied; a game switch moves it to the new game. */
  latestAppliedGameInfoFetch: GameInfoFetchTicket | null
  /**
   * Ticket of the latest `startGameSelection` (the target game), or of the shown game once that
   * selection fails; game-info writes for any other game are dropped.
   */
  targetGameSelection: GameInfoFetchTicket | null
  setSelectedTurn: (turn: number | null) => void
  setPerspectiveOverrideOrdinal: (ordinal: number | null) => void
  resetPerspectiveOverride: () => void
  setViewMode: (mode: ShellViewMode) => void
  setStorageAvailablePerspectives: (perspectives: number[] | null) => void
  clearStorageOnlyLoad: () => void
  /**
   * Make `gameId` the target game and take the ticket for its game-info fetch; call when the user
   * or startup picks a game, before the fetch starts.
   */
  startGameSelection: (gameId: string) => GameInfoFetchTicket
  /**
   * The selection's fetch failed: if it is still the target, the shown game becomes the target
   * again so its refreshes keep applying.
   */
  abandonGameSelection: (selection: GameInfoFetchTicket) => void
  /** Take the ticket for a refresh of `gameId`'s game info; call before the fetch starts. */
  startGameInfoFetch: (gameId: string) => GameInfoFetchTicket
  /**
   * Apply game-info refresh success: updates context, turn, and override rules.
   * Returns how the turns the shell can show changed, classified before the write.
   * A write for a game other than the target game, or whose fetch started before the latest
   * applied one for the same game, is dropped and reports `unchanged`.
   */
  applyGameInfoRefresh: (
    gameInfoFetch: GameInfoFetchTicket,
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

/**
 * The viewpoint override after a game-info write: an explicit override from the options wins;
 * a game switch otherwise clears it; a same-game write keeps it while the game still has that slot.
 */
function nextPerspectiveOverrideOrdinal(
  current: number | null,
  isGameSwitch: boolean,
  ctx: GameInfoShellContext,
  options: ApplyGameInfoRefreshOptions | undefined
): number | null {
  const fromOptions = options?.perspectiveOverrideOrdinal
  if (fromOptions !== undefined) return fromOptions
  if (isGameSwitch || current == null) return null
  return ctx.perspectives.some((p) => p.ordinal === current) ? current : null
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
      nextGameInfoFetchSequence: 0,
      latestAppliedGameInfoFetch: null,
      targetGameSelection: null,
      setSelectedTurn: (turn) => set({ selectedTurn: turn }),
      setPerspectiveOverrideOrdinal: (ordinal) => set({ perspectiveOverrideOrdinal: ordinal }),
      resetPerspectiveOverride: () => set({ perspectiveOverrideOrdinal: null }),
      setViewMode: (viewMode) => set({ viewMode }),
      setStorageAvailablePerspectives: (perspectives) =>
        set({ storageAvailablePerspectives: perspectives }),
      clearStorageOnlyLoad: () =>
        set({ storageOnlyLoad: false, storageAvailablePerspectives: null }),
      startGameSelection: (gameId) => {
        const sequence = get().nextGameInfoFetchSequence
        const selection = new GameInfoFetchTicket(gameId, sequence)
        set({ nextGameInfoFetchSequence: sequence + 1, targetGameSelection: selection })
        return selection
      },
      abandonGameSelection: (selection) => {
        const state = get()
        if (state.targetGameSelection !== selection) return
        set({ targetGameSelection: state.latestAppliedGameInfoFetch })
      },
      startGameInfoFetch: (gameId) => {
        const sequence = get().nextGameInfoFetchSequence
        set({ nextGameInfoFetchSequence: sequence + 1 })
        return new GameInfoFetchTicket(gameId, sequence)
      },
      applyGameInfoRefresh: (gameInfoFetch, ctx, options) => {
        const state = get()
        const latestApplied = state.latestAppliedGameInfoFetch
        const target = state.targetGameSelection
        const isForOtherThanTargetGame = target != null && gameInfoFetch.gameId !== target.gameId
        if (
          isForOtherThanTargetGame ||
          (latestApplied != null && gameInfoFetch.isSupersededBy(latestApplied))
        ) {
          return 'unchanged'
        }
        const { gameId } = gameInfoFetch
        const change = classifyGameInfoChange(
          state.lastShellGameId,
          state.gameInfoContext,
          gameId,
          ctx
        )
        const isGameSwitch = change === 'game-switched'
        const storageOnlyLoad = options?.storageOnlyLoad ?? false

        set({
          selectedGameId: gameId,
          gameInfoContext: ctx,
          // Viewpoints resolve in the shell, not here, so the store reports only a game switch.
          selectedTurn: nextSelectedTurn(state.selectedTurn, {
            isGameSwitch,
            previousViewpoint: null,
            viewpoint: null,
          }),
          perspectiveOverrideOrdinal: nextPerspectiveOverrideOrdinal(
            state.perspectiveOverrideOrdinal,
            isGameSwitch,
            ctx,
            options
          ),
          lastShellGameId: gameId,
          latestAppliedGameInfoFetch: gameInfoFetch,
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
