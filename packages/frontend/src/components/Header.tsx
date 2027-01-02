import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import type { AnalyticShellScope } from '../api/bff'
import { dismissConsoleUpdateFailure } from '../api/consoleUpdateClient'
import { ChevronDown, ChevronUp, MoreVertical, RefreshCw } from 'lucide-react'
import { restoreFocusToElementOrFallback } from '../lib/restoreFocus'
import { cn } from '../lib/utils'
import { mapSliderToZoom, mapZoomToSlider } from '../lib/mapZoom'
import { formatViewpointRowLabel } from '../lib/displayFormatters'
import type { ShellViewpointRow } from '../shell/shellContext'
import { useDisplayPreferencesStore } from '../stores/displayPreferences'
import { useSessionStore } from '../stores/session'
import { GameControl, type GameSelectionOptions } from './GameControl'
import { LoginModal } from './LoginModal'
import { AboutModal } from './AboutModal'
import { CheckForUpdatesModal } from './CheckForUpdatesModal'
import { DiagnosticsModal } from './DiagnosticsModal'
import { HeaderMenuItem } from './HeaderMenuItem'
import { SettingsModal } from './SettingsModal'
import { useConsoleUpdateCommand, useConsoleUpdateState } from './useConsoleUpdateState'
type ViewMode = 'tabular' | 'map'

type HeaderProps = {
  viewMode: ViewMode
  onViewModeChange: (mode: ViewMode) => void
  /** Current map zoom (React Flow); drives log-scale slider. */
  mapZoom: number
  onMapZoomSliderChange: (zoom: number) => void
  selectedGameId: string | null
  /** Called when the user commits a game id (list pick or add form). Triggers BFF refresh. */
  onCommitGameSelection: (gameId: string, options?: GameSelectionOptions) => void
  isGameRefreshPending: boolean
  isLoadAllTurnsPending?: boolean
  isLoadAllTurnsDisabled?: boolean
  onLoadAllTurns?: () => void
  reportShellError: (message: string) => void
  /** Upper bound of the turn controls; null disables them. */
  turnControlMax: number | null
  /** Selected turn; may exceed the viewpoint's latest turn when viewing predicted future turns. */
  shellTurnValue: number | null
  /** From shell context: selected turn is beyond latest stored turn. */
  isFuture: boolean
  setTurn: (turn: number) => void
  stepTurn: (delta: number) => void
  /** Viewpoint entries in game order; disabled when another player's slot is not selectable. */
  shellViewpoints: ShellViewpointRow[]
  /** Current viewpoint perspective slot (1-based; 0 spectator). */
  shellSelectedViewpointOrdinal: number | null
  onShellViewpointChange: (ordinal: number) => void
  analyticScope: AnalyticShellScope | null
  computeDiagnosticsEnabled: boolean
  /** True in an installed app, which can look up newer releases. */
  canCheckForUpdates: boolean
  /** When true, open the login modal (e.g. silent restore probe failed). */
  forceLoginModalOpen?: boolean
  onForceLoginModalOpenConsumed?: () => void
  onIdentityEstablished?: () => void
}

export function Header({
  viewMode,
  onViewModeChange,
  mapZoom,
  onMapZoomSliderChange,
  selectedGameId,
  onCommitGameSelection,
  isGameRefreshPending,
  isLoadAllTurnsPending = false,
  isLoadAllTurnsDisabled = false,
  onLoadAllTurns,
  reportShellError,
  turnControlMax,
  shellTurnValue,
  isFuture,
  setTurn,
  stepTurn,
  shellViewpoints,
  shellSelectedViewpointOrdinal,
  onShellViewpointChange,
  analyticScope,
  computeDiagnosticsEnabled,
  canCheckForUpdates,
  forceLoginModalOpen = false,
  onForceLoginModalOpenConsumed,
  onIdentityEstablished,
}: HeaderProps) {
  const isMapMode = viewMode === 'map'
  const loginName = useSessionStore((s) => s.name)
  const playerListLabelMode = useDisplayPreferencesStore((s) => s.playerListLabelMode)
  const [isLoginModalOpen, setIsLoginModalOpen] = useState(false)
  const [loginModalKey, setLoginModalKey] = useState(0)
  const [isSettingsOpen, setIsSettingsOpen] = useState(false)
  const [isAboutOpen, setIsAboutOpen] = useState(false)
  const consoleUpdate = useConsoleUpdateState({ isEnabled: canCheckForUpdates })
  const consoleUpdateCommand = useConsoleUpdateCommand()
  // Until the user opens or closes the dialog, it is open if an earlier install failed.
  const [updateDialogChoice, setUpdateDialogChoice] = useState<boolean | null>(null)
  const isInstallFailed =
    consoleUpdate.data?.status === 'failed' && consoleUpdate.data.reason === 'install_failed'
  // Both dialogs can open at launch, and one Escape would close both.
  const isCheckForUpdatesOpen = (updateDialogChoice ?? isInstallFailed) && !isLoginModalOpen
  const [isDiagnosticsOpen, setIsDiagnosticsOpen] = useState(false)
  const [isHeaderMenuOpen, setIsHeaderMenuOpen] = useState(false)
  const headerMenuIdRoot = useId()
  const headerMenuTriggerId = `${headerMenuIdRoot}-header-menu-trigger`
  const headerMenuPopoverId = `${headerMenuIdRoot}-header-menu-popover`
  const headerMenuContainerRef = useRef<HTMLDivElement>(null)
  const headerMenuTriggerRef = useRef<HTMLButtonElement>(null)
  const headerMenuReturnFocusRef = useRef<HTMLElement | null>(null)
  const changeLoginButtonRef = useRef<HTMLButtonElement>(null)
  const [turnInputDraft, setTurnInputDraft] = useState<string | null>(null)

  const turnReady = turnControlMax != null && shellTurnValue != null
  const showFutureTurn = turnReady && isFuture
  const committedTurnStr = shellTurnValue != null ? String(shellTurnValue) : ''

  const [turnInputDraftBasis, setTurnInputDraftBasis] = useState(committedTurnStr)
  if (turnInputDraftBasis !== committedTurnStr) {
    setTurnInputDraftBasis(committedTurnStr)
    if (turnInputDraft !== null) setTurnInputDraft(committedTurnStr)
  }
  if (!turnReady && turnInputDraft !== null) {
    setTurnInputDraft(null)
  }

  const displayTurnInput = turnInputDraft ?? committedTurnStr

  const closeCheckForUpdates = () => {
    setUpdateDialogChoice(false)
    if (consoleUpdate.data?.status === 'failed') {
      consoleUpdateCommand.mutate(dismissConsoleUpdateFailure)
    }
  }

  const openLoginModal = () => {
    setLoginModalKey((k) => k + 1)
    setIsLoginModalOpen(true)
  }

  const [isForceLoginModalOpenSeen, setIsForceLoginModalOpenSeen] = useState(false)
  if (forceLoginModalOpen !== isForceLoginModalOpenSeen) {
    setIsForceLoginModalOpenSeen(forceLoginModalOpen)
    if (forceLoginModalOpen) {
      setLoginModalKey((k) => k + 1)
      setIsLoginModalOpen(true)
    }
  }

  useEffect(() => {
    if (forceLoginModalOpen) onForceLoginModalOpenConsumed?.()
  }, [forceLoginModalOpen, onForceLoginModalOpenConsumed])

  const closeHeaderMenu = useCallback(() => {
    setIsHeaderMenuOpen(false)
  }, [])

  const closeHeaderMenuAndReturnFocus = useCallback(() => {
    const target = headerMenuReturnFocusRef.current
    setIsHeaderMenuOpen(false)
    restoreFocusToElementOrFallback(target, () => headerMenuTriggerRef.current)
  }, [])

  const openHeaderMenu = () => {
    headerMenuReturnFocusRef.current =
      document.activeElement instanceof HTMLElement ? document.activeElement : null
    setIsHeaderMenuOpen(true)
  }

  useEffect(() => {
    if (!isHeaderMenuOpen) return
    const onPointerDown = (e: MouseEvent) => {
      const el = headerMenuContainerRef.current
      if (el && !el.contains(e.target as Node)) {
        setIsHeaderMenuOpen(false)
      }
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        closeHeaderMenuAndReturnFocus()
      }
    }
    document.addEventListener('mousedown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('mousedown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [isHeaderMenuOpen, closeHeaderMenuAndReturnFocus])

  useLayoutEffect(() => {
    if (!isHeaderMenuOpen) return
    const root = headerMenuContainerRef.current
    if (!root) return
    const panel = root.querySelector<HTMLElement>(`#${CSS.escape(headerMenuPopoverId)}`)
    const firstAction = panel?.querySelector<HTMLElement>('button, [href], input, select, textarea')
    firstAction?.focus()
  }, [isHeaderMenuOpen, headerMenuPopoverId])

  return (
    <header className="flex shrink-0 items-center gap-3 border-b border-[#52575d] bg-[#40454a] px-3 py-1.5 text-slate-200">
      <div className="flex items-center gap-1.5">
        <button
          ref={changeLoginButtonRef}
          type="button"
          onClick={openLoginModal}
          className="rounded p-0.5 text-slate-400 hover:bg-white/10 hover:text-slate-300 focus:outline-none focus:ring-1 focus:ring-slate-400"
          aria-label="Change login"
          title="Change login"
        >
          <RefreshCw className="h-3.5 w-3.5" aria-hidden />
        </button>
        <span className="text-xs text-slate-400" title="Login identity">
          Login: <span className="text-slate-200">{loginName ?? '—'}</span>
        </span>
      </div>
      <LoginModal
        key={loginModalKey}
        isOpen={isLoginModalOpen}
        onClose={() => setIsLoginModalOpen(false)}
        getFocusRestoreFallback={() => changeLoginButtonRef.current}
        onIdentityEstablished={onIdentityEstablished}
        reportShellError={reportShellError}
      />
      <GameControl
        selectedGameId={selectedGameId}
        onCommitGameSelection={onCommitGameSelection}
        isGameRefreshPending={isGameRefreshPending}
        reportShellError={reportShellError}
      />
      <div className="flex items-center gap-1.5" title="Turn (game year)">
        <span className="text-xs text-slate-400">Turn</span>
        {turnReady ? (
          <div className="flex items-stretch rounded border border-[#52575d] bg-[#35393e]">
            <button
              type="button"
              aria-label="Decrease turn"
              disabled={shellTurnValue <= 1}
              onClick={() => stepTurn(-1)}
              className={cn(
                'flex items-center justify-center px-1 text-slate-300 hover:bg-white/10 hover:text-slate-100',
                'focus:outline-none focus-visible:ring-1 focus-visible:ring-slate-400',
                'disabled:pointer-events-none disabled:opacity-40'
              )}
            >
              <ChevronDown className="h-3.5 w-3.5" aria-hidden />
            </button>
            {showFutureTurn ? (
              <span
                className="min-w-11 border-x border-[#52575d] px-1 py-0.5 text-center text-xs tabular-nums text-slate-200"
                aria-label={`Turn number ${shellTurnValue} (future)`}
              >
                {shellTurnValue} (future)
              </span>
            ) : (
              <input
                type="number"
                min={1}
                step={1}
                aria-label="Turn number"
                value={displayTurnInput}
                onChange={(e) => setTurnInputDraft(e.target.value)}
                onFocus={() => setTurnInputDraft(committedTurnStr)}
                onBlur={() => {
                  setTurnInputDraft(null)
                  const parsed = Number.parseInt(displayTurnInput.trim(), 10)
                  if (Number.isFinite(parsed)) {
                    setTurn(parsed)
                  }
                }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    ;(e.target as HTMLInputElement).blur()
                  }
                }}
                className={cn(
                  'w-11 border-x border-[#52575d] bg-transparent py-0.5 text-center text-xs tabular-nums text-slate-200',
                  '[-moz-appearance:textfield] [&::-webkit-inner-spin-button]:appearance-none [&::-webkit-outer-spin-button]:appearance-none',
                  'focus:outline-none focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-slate-400'
                )}
              />
            )}
            <button
              type="button"
              aria-label="Increase turn"
              onClick={() => stepTurn(1)}
              className={cn(
                'flex items-center justify-center px-1 text-slate-300 hover:bg-white/10 hover:text-slate-100',
                'focus:outline-none focus-visible:ring-1 focus-visible:ring-slate-400'
              )}
            >
              <ChevronUp className="h-3.5 w-3.5" aria-hidden />
            </button>
          </div>
        ) : (
          <span className="text-xs text-slate-400">—</span>
        )}
      </div>
      <div className="flex items-center gap-1.5" title="Viewpoint">
        <span className="text-xs text-slate-400">Viewpoint</span>
        {shellViewpoints.length > 0 && shellSelectedViewpointOrdinal != null ? (
          <select
            aria-label="Viewpoint"
            value={String(shellSelectedViewpointOrdinal)}
            onChange={(e) => {
              const next = Number.parseInt(e.target.value, 10)
              if (!Number.isFinite(next)) {
                return
              }
              const row = shellViewpoints.find((v) => v.ordinal === next)
              if (row?.disabled) {
                return
              }
              onShellViewpointChange(next)
            }}
            className={cn(
              'max-w-[12rem] cursor-pointer truncate rounded border border-[#52575d] bg-[#35393e]',
              'py-0.5 pl-1 pr-6 text-xs text-slate-200',
              'focus:outline-none focus-visible:ring-1 focus-visible:ring-slate-400'
            )}
          >
            {shellViewpoints.map(({ ordinal, player, disabled }) => (
              <option key={ordinal} value={String(ordinal)} disabled={disabled}>
                {formatViewpointRowLabel(playerListLabelMode, player)}
              </option>
            ))}
          </select>
        ) : (
          <span className="text-xs text-slate-400">—</span>
        )}
      </div>
      <div className="ml-auto flex items-center gap-2">
        <div className="flex rounded border border-[#52575d]">
          <button
            type="button"
            onClick={() => onViewModeChange('tabular')}
            className={cn(
              'px-2.5 py-1 text-xs font-medium text-slate-200',
              viewMode === 'tabular'
                ? 'bg-[#52575d] text-slate-100'
                : 'bg-transparent text-slate-400 hover:bg-white/10 hover:text-slate-300'
            )}
          >
            Tabular
          </button>
          <button
            type="button"
            onClick={() => onViewModeChange('map')}
            className={cn(
              'px-2.5 py-1 text-xs font-medium text-slate-200',
              viewMode === 'map'
                ? 'bg-[#52575d] text-slate-100'
                : 'bg-transparent text-slate-400 hover:bg-white/10 hover:text-slate-300'
            )}
          >
            Map
          </button>
        </div>
        <div className="flex items-center gap-1.5">
          <span className="text-xs text-slate-400">Scale</span>
          <input
            type="range"
            min={0}
            max={1000}
            step={1}
            value={mapZoomToSlider(mapZoom)}
            onChange={(e) => onMapZoomSliderChange(mapSliderToZoom(Number(e.target.value)))}
            disabled={!isMapMode}
            className={cn(
              'h-1.5 w-32 accent-slate-400',
              !isMapMode && 'cursor-not-allowed opacity-50'
            )}
            title={
              isMapMode
                ? 'Map zoom — log scale: equal movement multiplies zoom by the same factor (same as scroll wheel)'
                : 'Enable map mode to use scale'
            }
          />
          <span className="w-10 text-right text-xs text-slate-400">
            {Number.isFinite(mapZoom) ? Math.round(mapZoom * 100) : 100}%
          </span>
        </div>
        <div ref={headerMenuContainerRef} className="relative">
          <button
            ref={headerMenuTriggerRef}
            type="button"
            id={headerMenuTriggerId}
            aria-haspopup="dialog"
            aria-expanded={isHeaderMenuOpen}
            aria-controls={isHeaderMenuOpen ? headerMenuPopoverId : undefined}
            onClick={() =>
              isHeaderMenuOpen ? closeHeaderMenuAndReturnFocus() : openHeaderMenu()
            }
            className={cn(
              'rounded p-1 text-slate-400 hover:bg-white/10 hover:text-slate-300',
              'focus:outline-none focus:ring-1 focus:ring-slate-400'
            )}
            aria-label="Open menu"
            title="Menu"
          >
            <MoreVertical className="h-4 w-4" aria-hidden />
          </button>
          {isHeaderMenuOpen && (
            <div
              id={headerMenuPopoverId}
              role="dialog"
              aria-modal="false"
              aria-label="Header menu"
              className={cn(
                'absolute right-0 top-full z-50 mt-1 min-w-[10rem] rounded border border-[#52575d]',
                'bg-[#40454a] py-1 shadow-lg'
              )}
            >
              <HeaderMenuItem
                onSelect={() => {
                  closeHeaderMenu()
                  setIsAboutOpen(true)
                }}
              >
                About
              </HeaderMenuItem>
              {canCheckForUpdates && (
                <HeaderMenuItem
                  onSelect={() => {
                    closeHeaderMenu()
                    setUpdateDialogChoice(true)
                  }}
                >
                  {consoleUpdate.data?.status === 'ready'
                    ? 'Restart to update...'
                    : 'Check for updates...'}
                </HeaderMenuItem>
              )}
              <div
                role="separator"
                aria-orientation="horizontal"
                className="my-1 h-px bg-[#52575d]"
              />
              <HeaderMenuItem
                onSelect={() => {
                  closeHeaderMenu()
                  setIsDiagnosticsOpen(true)
                }}
              >
                Diagnostics
              </HeaderMenuItem>
              <div
                role="separator"
                aria-orientation="horizontal"
                className="my-1 h-px bg-[#52575d]"
              />
              <HeaderMenuItem
                disabled={
                  isLoadAllTurnsDisabled ||
                  isLoadAllTurnsPending ||
                  isGameRefreshPending ||
                  selectedGameId == null ||
                  onLoadAllTurns == null
                }
                onSelect={() => {
                  closeHeaderMenu()
                  onLoadAllTurns?.()
                }}
              >
                {isLoadAllTurnsPending ? 'Loading all turns…' : 'Load all turns'}
              </HeaderMenuItem>
              <div
                role="separator"
                aria-orientation="horizontal"
                className="my-1 h-px bg-[#52575d]"
              />
              <HeaderMenuItem
                onSelect={() => {
                  closeHeaderMenu()
                  setIsSettingsOpen(true)
                }}
              >
                Settings...
              </HeaderMenuItem>
            </div>
          )}
        </div>
      </div>
      {isSettingsOpen && (
        <SettingsModal
          onClose={() => setIsSettingsOpen(false)}
          returnFocusRef={headerMenuTriggerRef}
        />
      )}
      {isAboutOpen && (
        <AboutModal onClose={() => setIsAboutOpen(false)} returnFocusRef={headerMenuTriggerRef} />
      )}
      {isCheckForUpdatesOpen && (
        <CheckForUpdatesModal
          onClose={closeCheckForUpdates}
          onTryAgain={() => setUpdateDialogChoice(true)}
          returnFocusRef={headerMenuTriggerRef}
        />
      )}
      {isDiagnosticsOpen && (
        <DiagnosticsModal
          onClose={() => setIsDiagnosticsOpen(false)}
          analyticScope={analyticScope}
          computeDiagnosticsEnabled={computeDiagnosticsEnabled}
          returnFocusRef={headerMenuTriggerRef}
        />
      )}
    </header>
  )
}
