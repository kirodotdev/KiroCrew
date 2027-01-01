import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { flushSync } from 'react-dom'
import { motion, AnimatePresence, Reorder } from 'framer-motion'
import { usePointerDrag } from '../hooks/usePointerDrag'
import { useLongPressReorder } from '../hooks/useLongPressReorder'
import { useImeGuard } from '../hooks/useImeGuard'
import { useScrollEdges } from '../hooks/useScrollEdges'
import { useWheelToHorizontal } from '../hooks/useWheelToHorizontal'
import { TAB_ID_ATTR, useRevealActiveTab } from '../hooks/useRevealActiveTab'
import { useKeyboardLift } from '../hooks/useKeyboardLift'
import { useIsMobile } from '../hooks/useIsMobile'
import { beginPanelSlide } from '../utils/panelSlide'
import { isTerminalFullscreenAllowed, findKeycap, fullscreenKeycap, fullscreenAriaKeyshortcuts, terminalChord } from '../utils/terminalFullscreen'
import { TerminalSquare, Plus, X, XSquare, PictureInPicture2, MoreHorizontal, EyeOff, PanelRight, PanelBottom, Loader2, Maximize2, Minimize2, Search, Copy } from 'lucide-react'
import { DropdownMenuItem } from './ui/dropdown-menu'
import { ContextMenu, ContextMenuTrigger, ContextMenuContent, ContextMenuItem, ContextMenuSeparator } from './ui/context-menu'
import { Input } from './ui'
import { AllTabsMenu } from './AllTabsMenu'
import { useTranslation } from 'react-i18next'
import { TabCloseMenuItems, batchCloseConfirm, openTabCloseMenu, type TabCloseActions } from './TabCloseMenu'
import { useConfirm } from './ConfirmDialog'
import { disposeTerminalSession, useDeleteTerminalSession, prewarmTerminal, preloadTerminal, openTerminalSearch, copyTerminalOutput } from './terminalSessions'
import CliPanel from './LazyCliPanel'
import ErrorNotice from './ErrorNotice'
import { getTerminalTitle, useTerminalTitle, disposeTerminalConnection } from '../utils/terminalRegistry'
import { useAppSelector } from '../store'
import { selectActiveSlotProject } from '../store/chatSlice'
import { openPopout as openTerminalPopout, isPopoutOpen as isTerminalPopoutOpen, focusPopout as focusTerminalPopout, bringBack as bringBackTerminalPopout, returnSelfToMain } from '../utils/terminalPopout'
import {
  useBottomTerminal, useTerminalHydratePending, addTab, removeTab, hasTab, setActiveTab, setTabsOrder,
  renameTab, capTerminalName,
  openBottomTerminal, closeBottomTerminal, setBottomTerminalHeight, setBottomTerminalWidth,
  toggleTerminalPosition, toggleTerminalFullscreen, setTerminalFullscreen, useTerminalFullscreen, MIN_WIDTH, MAX_VH, MAX_VW,
  setTerminalCloseFailed, useTerminalCloseFailed, releaseRightDockExit, isBottomTerminalOpen,
  type TermTab,
} from '../hooks/useBottomTerminal'
import { OWNS_SCROLL_X_PROPS } from '../hooks/useTrackpadSwipe'

import { i18nT } from '../i18n/t'
import { uiLocation } from '../uiLocations/uiLocation'
import { useGuideRevealScope } from '../guide/GuideRevealScope'
import { isMac } from '../utils/platform'
import { TERMINAL_TAB_COMMAND_EVENT, type TerminalTabCommand } from '../lib/panelToggleShortcuts'
import { whenIdle as whenIdleWithin } from '../lib/whenIdle'

/** Longest a phone waits for an idle moment to build a restored terminal. */
const PREWARM_IDLE_TIMEOUT_MS = 4000

/** Run `fn` at an idle moment (at most PREWARM_IDLE_TIMEOUT_MS away); returns the cancel. */
const whenIdle = (fn: () => void) => whenIdleWithin(fn, PREWARM_IDLE_TIMEOUT_MS)
/** Latest: open the terminal even if the slide never reports completion. */
const SETTLE_CEILING_MS = 700

function useTermTabTitle(tab: TermTab): string {
  const { t } = useTranslation()
  const liveTitle = useTerminalTitle(tab.id)
  return tab.name || liveTitle || t('components.bottomTerminalPanel.terminal')
}

function TermTabRowTitle({ tab }: { tab: TermTab }) {
  return <>{useTermTabTitle(tab)}</>
}

/** A terminal tab chip — mirrors the activity-bar SidePanel TabChip design.
 *  `hintId` names the strip's visible editing helper (rendered outside the
 *  scrolling tablist by TerminalTabsView), which the editor is described by;
 *  `onEditingChange` tells the strip when to show it. */
function TabChip({ tab, active, closing = false, hintId, closeActions, onSelect, onEditingChange }: {
  tab: TermTab; active: boolean; closing?: boolean; hintId: string
  /** Also carries the × control's `onClose`. */
  closeActions: TabCloseActions
  onSelect: () => void; onEditingChange: (editing: boolean) => void
}) {
  const { onClose } = closeActions
  const { t } = useTranslation()
  const ime = useImeGuard()
  const title = useTermTabTitle(tab)
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState('')
  const editingRef = useRef(false)
  const menuRenameRef = useRef(false)
  const chipRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const { tabs, activeId } = useBottomTerminal()
  // The first click selects immediately so the terminal can accept typing.
  // Keep its prior selection through autofocus blur for a matching dblclick.
  const priorActiveRef = useRef<string | null>(null)
  const clearPriorActive = useCallback(() => { priorActiveRef.current = null }, [])

  useEffect(clearPriorActive, [tabs, closing, clearPriorActive])
  useEffect(() => {
    if (activeId !== tab.id) clearPriorActive()
  }, [activeId, tab.id, clearPriorActive])

  useEffect(() => {
    if (editing) {
      inputRef.current?.focus()
      inputRef.current?.select()
    }
  }, [editing])

  // The helper lives outside the scrolling tablist (which would clip it), so
  // the strip has to be told; the cleanup also covers a tab closed mid-edit.
  useEffect(() => {
    if (!editing) return
    onEditingChange(true)
    return () => onEditingChange(false)
  }, [editing, onEditingChange])

  useLayoutEffect(() => {
    // Refocusing before the input unmounts scrolls its wider box into view.
    // Reconcile once the label is back so the strip retains the outline inset.
    if (!editing && document.activeElement === chipRef.current) {
      chipRef.current?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
    }
  }, [editing])

  const beginRename = () => {
    clearPriorActive()
    if (closing || editingRef.current) return
    // Renaming an inactive tab must not reveal its CliPanel: the terminal's
    // visibility autofocus would blur and immediately commit the editor.
    setDraft(capTerminalName(title))
    editingRef.current = true
    setEditing(true)
  }
  const finishRename = (save: boolean, restoreFocus: boolean) => {
    // Escape/Enter can unmount the focused input and trigger blur. Only the
    // first completion owns the edit, so cancellation can never become a save.
    if (!editingRef.current) return
    editingRef.current = false
    if (save) renameTab(tab.id, draft)
    setEditing(false)
    if (restoreFocus) chipRef.current?.focus()
  }

  return (
    <ContextMenu>
      <ContextMenuTrigger asChild disabled={editing || closing}>
        <div
          ref={chipRef}
          role="tab"
          {...{ [TAB_ID_ATTR]: tab.id }}
          aria-label={title}
          aria-selected={active}
          aria-busy={closing || undefined}
          aria-keyshortcuts="F2"
          tabIndex={0}
          onFocus={(e) => {
            if (e.target === e.currentTarget) {
              e.currentTarget.scrollIntoView({ block: 'nearest', inline: 'nearest' })
            }
          }}
          // A second primary press belongs to the same potential double-click;
          // close/context actions must not inherit that selection snapshot.
          onPointerDownCapture={(e) => {
            if (e.button !== 0 || (e.target as HTMLElement).closest('button, input')) clearPriorActive()
          }}
          // A touch hold belongs to the strip's reorder gesture, which opens
          // this menu itself when the finger lifts in place; the trigger's own
          // 700ms touch timer would open it mid-hold. Preventing the press is
          // what makes Radix skip that timer, and it keeps click and pan.
          onPointerDown={(e) => { if (e.pointerType === 'touch') e.preventDefault() }}
          onPointerCancel={clearPriorActive}
          onDragStartCapture={clearPriorActive}
          onContextMenuCapture={clearPriorActive}
          onClick={(e) => {
            if (closing || editingRef.current || e.detail > 1) return
            priorActiveRef.current = e.detail === 0 ? null : activeId
            onSelect()
          }}
          onDoubleClick={(e) => {
            if ((e.target as HTMLElement).closest('button, input') || closing || editingRef.current) return
            const priorActive = priorActiveRef.current
            if (priorActive && priorActive !== tab.id && activeId === tab.id && hasTab(priorActive)) {
              // Flush visibility AND its autofocus before beginRename mounts the
              // input; batching both lets the restored terminal blur-save it.
              flushSync(() => setActiveTab(priorActive))
            }
            beginRename()
          }}
          onKeyDown={(e) => {
            if (e.target !== e.currentTarget) return
            if (e.key === 'F2') { e.preventDefault(); e.stopPropagation(); beginRename() }
            if (e.key === 'Enter' || e.key === ' ') {
              e.preventDefault()
              clearPriorActive()
              if (!closing) onSelect()
            }
          }}
          // Chromium on Windows enters middle-click autoscroll on the
          // middle-button MOUSEDOWN when the target sits in a scroll container
          // (the tab strip is overflow-x-auto), and then `auxclick` never fires,
          // so the close below never runs. Not while renaming: the field inside
          // this chip must keep its own middle-button behaviour.
          onMouseDownCapture={(e) => { if (e.button === 1 && !editing) e.preventDefault() }}
          onAuxClick={(e) => {
            if (e.button === 1 && !closing && !editing) {
              e.preventDefault()
              clearPriorActive()
              onClose()
            }
          }}
          // Three states, each in its own vocabulary: the selected tab is the
          // elevated pill; an inactive tab is bare text; an editing tab sheds
          // the pill entirely, leaving the filled text field as the only box —
          // so a field can never be mistaken for a focus ring around a pill.
          // Keyboard focus is split the same way. The selected pill keeps the
          // global 2px accent outline: ring and pill are one element there, so
          // the ring can only read as focus ON the selection. An inactive chip
          // paints the same 2px outline in NEUTRAL `--muted` instead. Focus
          // lands on an inactive chip after every rename of a tab that is not
          // selected, and an accent ring there stands beside the selected pill
          // as a second selection whatever its strength — the strip's selection
          // grammar is fill plus accent, so the cue differs in COLOUR, as the
          // swatch hover cue does (frontend-conventions § Animations). `--muted`
          // is the lightest neutral token clearing the 3:1 non-text floor on
          // `--bg` in both default themes; the utilities outspecify the bare
          // global `:focus-visible` rule, and the offset is restated so the
          // extent stays the 4px the strip's gutter reserves.
          className={`group relative flex items-center gap-1.5 h-8 pl-3 pr-1.5 rounded-full cursor-pointer shrink-0 max-w-[240px] select-none border transition-colors ${
            editing ? 'bg-transparent border-transparent text-text'
              : active ? 'bg-bg-elevated border-border text-text-strong shadow-sm' : 'bg-transparent border-transparent text-muted hover:text-text hover:bg-bg-hover focus-visible:outline-2 focus-visible:outline-muted focus-visible:outline-offset-2'
          } ${closing ? 'opacity-60' : ''}`}
        >
          <span className="shrink-0 opacity-80"><TerminalSquare size={13} /></span>
          {editing ? (
            <Input
              ref={inputRef}
              aria-label={t('terminalTab.name')}
              aria-describedby={hintId}
              value={draft}
              // A filled field, not a ring: the strip's hover wash is the one
              // fill that stands off the bare chip on every theme (the shared
              // Input's elevated fill is near-invisible on the panel's own
              // background). The helper it is described by stays visible
              // beneath the strip while typing (see TerminalTabsView).
              className="w-36 h-6 px-1 py-0 text-[12.5px] bg-bg-hover"
              onChange={(e) => setDraft(capTerminalName(e.target.value))}
              onPointerDown={(e) => e.stopPropagation()}
              onClick={(e) => e.stopPropagation()}
              onDoubleClick={(e) => e.stopPropagation()}
              onAuxClick={(e) => e.stopPropagation()}
              {...ime.bindComposition({ onBlur: () => finishRename(true, false) })}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  if (ime.claimEnter(e)) finishRename(true, true)
                } else if (e.key === 'Escape') {
                  if (ime.claimKey(e)) { e.preventDefault(); finishRename(false, true) }
                }
                // Editing keys belong to the editor, never to the strip's
                // shortcuts or the reorder gesture.
                e.stopPropagation()
              }}
            />
          ) : (
            <span className="min-w-0 text-[12.5px] truncate text-left">{title}</span>
          )}
          {/* The editor stands alone: with the close control beside it, a click
              meant to leave the field would blur-save and then kill the shell. */}
          {!editing && (
            <div className="flex items-center gap-0.5 shrink-0">
              {/* Closing remains visible while the popout's final batch of PTY DELETEs settles. */}
              <button
                onPointerDown={(e) => e.stopPropagation()}
                onClick={(e) => { e.stopPropagation(); clearPriorActive(); if (!closing) onClose() }}
                disabled={closing}
                className={`shrink-0 -ml-0.5 flex items-center justify-center w-[18px] h-[18px] rounded-full transition-all bg-transparent border-none cursor-pointer text-muted hover:text-text hover:bg-bg-hover ${active || closing ? 'opacity-70' : 'opacity-0 group-hover:opacity-70 focus-visible:opacity-70 [@media(hover:none)]:opacity-70'}`}
                title={closing ? t('components.bottomTerminalPanel.closing_terminal') : t('components.bottomTerminalPanel.close_terminal')}
                aria-label={closing ? t('components.bottomTerminalPanel.closing_terminal') : t('components.bottomTerminalPanel.close_terminal')}
              >
                {closing ? <Loader2 size={12} className="animate-spin" /> : <X size={12} />}
              </button>
            </div>
          )}
        </div>
      </ContextMenuTrigger>
      <ContextMenuContent onCloseAutoFocus={(e) => {
        // Wait until the menu releases its focus trap before mounting the editor.
        if (menuRenameRef.current) {
          e.preventDefault()
          menuRenameRef.current = false
          beginRename()
        }
      }}>
        <ContextMenuItem disabled={closing} aria-keyshortcuts="F2" onSelect={() => { menuRenameRef.current = true }}>
          {t('terminalTab.rename')}
          {/* The shortcut a sighted user can otherwise never discover: F2 is
              declared on the chip (aria-keyshortcuts) but nothing shows it.
              Same shape as the nav rail's chord badge — a muted trailing span,
              aria-hidden so the item's accessible name stays "Rename" while the
              menuitem's own aria-keyshortcuts carries it to assistive tech.
              `data-i18n-opaque` marks it as keycap data, not copy, for the
              render-time i18n scan. Inline rather than a shared primitive:
              this is the one menu in the tree that shows a shortcut. */}
          <span aria-hidden="true" data-i18n-opaque="" data-testid="terminal-rename-shortcut" className="ml-auto pl-4 text-[11px] leading-none text-muted">
            F2
          </span>
        </ContextMenuItem>
        {tab.name && (
          <ContextMenuItem disabled={closing} onSelect={() => renameTab(tab.id, '')}>
            {t('terminalTab.automatic_name')}
          </ContextMenuItem>
        )}
        <ContextMenuSeparator />
        <TabCloseMenuItems {...closeActions} scope="terminals" />
      </ContextMenuContent>
    </ContextMenu>
  )
}

/** One reorderable chip in the strip. A component rather than inline JSX inside
 *  the map: each chip owns its own long-press drag state, and a hook cannot be
 *  called from a loop. */
function DraggableTermTab({ tab, active, closing, separator, hintId, onSelect, onEditingChange, ...closeActions }: TabCloseActions & {
  tab: TermTab; active: boolean; closing: boolean; separator: boolean; hintId: string
  onSelect: () => void; onEditingChange: (editing: boolean) => void
}) {
  // One touch hold, two outcomes: move the finger to reorder, lift it in place
  // to open the close menu. Precise pointers drag on press and right-click for
  // the menu; touch swipes keep scrolling the strip.
  const { itemProps, dragging } = useLongPressReorder({ onHoldRelease: openTabCloseMenu })
  return (
    <Reorder.Item
      value={tab}
      {...itemProps}
      // The ring is the only feedback a press-and-hold gets before the finger
      // moves; without it an armed drag looks identical to a missed one.
      className={`relative shrink-0 list-none rounded-full ${dragging ? 'ring-1 ring-accent' : ''}`}
      transition={{ type: 'spring', stiffness: 700, damping: 45 }}
    >
      {separator && (
        <span aria-hidden="true" className="absolute -left-[4.5px] top-1/2 -translate-y-1/2 w-px h-4 bg-border" />
      )}
      <TabChip tab={tab} active={active} closing={closing} hintId={hintId} closeActions={closeActions} onSelect={onSelect} onEditingChange={onEditingChange} />
    </Reorder.Item>
  )
}

interface PendingPopoutClose {
  targets: TermTab[]
  finished: boolean
}

/**
 * The tabbed terminal view (strip + per-tab CliPanel bodies), shared by the
 * docked bottom panel and the popped-out terminal window
 * (`TerminalPopoutFrame`). Every terminal stays mounted (hidden when
 * inactive) so the xterm session + scrollback survive tab switches.
 *
 * `variant` picks the host-specific chrome:
 *  - `dock`: chips offer move-to-chat; the strip ends with pop-out + hide.
 *  - `popout`: no move-to-chat (there is no chat in that window); the strip
 *    ends with a "Return" control that re-docks the panel in the main window.
 */
/** The PTY kill is best-effort (a server-side reaper backstops it), but a
 *  rejected DELETE still must not vanish: the tab is already gone locally, so a
 *  silent failure would leave the user unaware a shell is still running.
 *  Nothing here is a draft, so the hand-off is on. */
function TerminalCloseErrorNotice() {
  const closeFailed = useTerminalCloseFailed()
  return (
    <ErrorNotice
      variant="inline"
      askAgent
      testId="terminal-close-error"
      className="mx-2 my-1"
      message={closeFailed ? i18nT('components.bottomTerminalPanel.close_failed') : ''}
      onDismiss={() => setTerminalCloseFailed(false)}
    />
  )
}

export function TerminalTabsView({ variant, deferOpen = false }: { variant: 'dock' | 'popout'; deferOpen?: boolean }) {
  const { tabs, activeId, position } = useBottomTerminal()
  const fullscreen = useTerminalFullscreen()
  // Set by the menu's Find item; read once the menu has released focus.
  const menuFindRef = useRef(false)
  // Fullscreen is a desktop-only affordance (isTerminalFullscreenAllowed): it
  // fills the dashboard content area, which only has its own stacking context on
  // desktop. On a mobile viewport the shell's nav drawer and scrims must paint
  // over the content, so a maximized terminal there would cover them. Hide the
  // control, gate the dock chord, and drop fullscreen if the viewport narrows
  // into mobile while it is on.
  const isMobile = useIsMobile()
  const fullscreenAllowed = isTerminalFullscreenAllowed(isMobile)
  useEffect(() => {
    if (!fullscreenAllowed && fullscreen) setTerminalFullscreen(false)
  }, [fullscreenAllowed, fullscreen])
  const fullscreenShortcut = fullscreenKeycap(isMac)
  const exitFullscreenTitle = fullscreenShortcut
    ? i18nT('components.bottomTerminalPanel.exit_fullscreen_shortcut', { shortcut: fullscreenShortcut })
    : i18nT('components.bottomTerminalPanel.exit_fullscreen')
  // Tabs restored from storage are unverified until the backend has said which
  // shells still exist. Nothing is drawn for them before that ruling — a
  // mounted CliPanel would reconnect and spawn a shell for a tab the probe is
  // about to drop, and a strip chip would offer to close a tab that may be
  // gone already. One probe round-trip, then the kept tabs mount as usual.
  const hydratePending = useTerminalHydratePending()
  // A rejected PTY delete lands in the close-failed flag (set by the hook), which
  // the always-mounted panel root renders (see BottomTerminalPanel below) —
  // closing the LAST tab unmounts this strip before a delayed rejection arrives.
  const del = useDeleteTerminalSession()
  const [closingIds, setClosingIds] = useState<ReadonlySet<string>>(() => new Set())
  const { confirm, confirmDialog, confirmOpen } = useConfirm()
  // The strip stays live behind the confirm, so a batch resolves its targets
  // against the tabs as they are when the answer arrives.
  const tabsRef = useRef(tabs)
  tabsRef.current = tabs
  const mountedRef = useRef(true)
  const pendingPopoutCloseRef = useRef<PendingPopoutClose | null>(null)
  // Chips with an open name editor. A count rather than an id: a second
  // editor can open (F2 on another tab) before the first's blur-save lands.
  const [editingCount, setEditingCount] = useState(0)
  const onEditingChange = useCallback((editing: boolean) => {
    setEditingCount(n => n + (editing ? 1 : -1))
  }, [])
  const hintId = useId()

  // Edge cues for the tab strip: it hides its scrollbar, so a gradient is the
  // only signal that tabs continue past the clipped edge. The scroller keeps
  // its box as tabs open/close/rename, so remeasure on the tabs list.
  const [attachEdges, edges, remeasure] = useScrollEdges<HTMLUListElement>()
  const attachWheel = useWheelToHorizontal<HTMLUListElement>()
  const [attachReveal, reveal] = useRevealActiveTab<HTMLUListElement>(activeId)
  const attachScroller = useCallback((node: HTMLUListElement | null) => {
    attachEdges(node)
    attachWheel(node)
    attachReveal(node)
  }, [attachEdges, attachWheel, attachReveal])
  useEffect(() => { remeasure() }, [tabs, remeasure])

  // New tabs spawn in the selected session's project directory when one is
  // set; otherwise the backend's default cwd applies.
  const activeSlotProject = useAppSelector(selectActiveSlotProject)

  const finishTargets = useCallback((targets: readonly TermTab[]) => {
    for (const tab of targets) {
      disposeTerminalSession(tab.id)
      removeTab(tab.id)
    }
  }, [])

  const finishPendingPopoutClose = useCallback(() => {
    const pending = pendingPopoutCloseRef.current
    if (!pending || pending.finished) return
    pending.finished = true
    finishTargets(pending.targets)
    pendingPopoutCloseRef.current = null
  }, [finishTargets])

  useEffect(() => {
    mountedRef.current = true
    if (variant !== 'popout') {
      return () => { mountedRef.current = false }
    }
    const finishOnUnload = () => finishPendingPopoutClose()
    window.addEventListener('pagehide', finishOnUnload)
    return () => {
      mountedRef.current = false
      window.removeEventListener('pagehide', finishOnUnload)
      finishOnUnload()
    }
  }, [finishPendingPopoutClose, variant])

  /** Close terminal tabs: kill backend PTYs (best-effort), tear down local WS +
   *  xterm state, then drop them from the store.
   *
   *  In the popout, a batch that empties the tab list waits for every DELETE to
   *  settle before removing tabs, so rejected deletes can still set the shared
   *  close-failed flag while this window exists. If the user closes the popout
   *  during that wait, the pagehide/unmount cleanup above removes the same tabs
   *  synchronously so stale persisted tabs cannot reconnect later.
   *
   *  Each target's connection is released BEFORE its DELETE is issued, never
   *  after the wait: a socket that closes while the connection is still live
   *  schedules a redial (≥1s backoff), and a redial landing inside the DELETE
   *  window spawns a replacement PTY that the batch never asked for and no
   *  longer has a tab to close, leaving it to the server's orphan reaper.
   *  Releasing first clears the reconnect timer, so the only shells the batch
   *  can leave behind are ones whose DELETE itself failed.
   *
   *  Every tab is a running shell, so a batch of more than one asks first
   *  (`batchCloseConfirm`); a single close does not, like its × control. */
  const closeTabs = useCallback(async (ids: readonly string[]) => {
    if (closingIds.size > 0 || confirmOpen) return
    const requested = new Set(ids)
    // The same name each chip shows: its label, else the shell's live title.
    const names = tabs.filter(tab => requested.has(tab.id))
      .map(tab => tab.name || getTerminalTitle(tab.id) || i18nT('components.bottomTerminalPanel.terminal'))
    const asked = batchCloseConfirm([], names)
    if (asked && !await confirm(asked)) return
    if (!mountedRef.current || pendingPopoutCloseRef.current) return
    const current = tabsRef.current
    const targets = current.filter(tab => requested.has(tab.id))
    if (targets.length === 0) return

    if (variant === 'popout' && targets.length === current.length) {
      pendingPopoutCloseRef.current = { targets, finished: false }
      setClosingIds(new Set(targets.map(tab => tab.id)))
      for (const tab of targets) disposeTerminalConnection(tab.id)
      void Promise.allSettled(targets.map(tab => del.mutateAsync(tab.id))).then(() => {
        finishPendingPopoutClose()
        if (mountedRef.current) setClosingIds(new Set())
      })
      return
    }

    for (const tab of targets) del.mutate(tab.id)
    finishTargets(targets)
  }, [closingIds.size, confirm, confirmOpen, del, finishPendingPopoutClose, finishTargets, tabs, variant])

  // The close / previous / next terminal chords act on this strip as its × and
  // a click on a tab do; previous and next wrap. Not while restored tabs are
  // unverified, when the strip draws no tabs to act on.
  useEffect(() => {
    if (hydratePending) return
    const onCommand = (e: Event) => {
      const command = (e as CustomEvent<TerminalTabCommand>).detail
      if (!activeId) return
      if (command === 'close') { void closeTabs([activeId]); return }
      const i = tabs.findIndex(tab => tab.id === activeId)
      const target = tabs[(i + (command === 'next' ? 1 : -1) + tabs.length) % tabs.length]
      if (target) setActiveTab(target.id)
    }
    window.addEventListener(TERMINAL_TAB_COMMAND_EVENT, onCommand)
    return () => window.removeEventListener(TERMINAL_TAB_COMMAND_EVENT, onCommand)
  }, [hydratePending, activeId, tabs, closeTabs])

  /** Detach the WHOLE panel into its own browser window. Order matters, twice
   *  over: `openPopout` must run synchronously in the click (window.open needs
   *  the user activation), and this window's WebSockets are released only
   *  AFTER the popout window actually opened — a vetoed popup (blocker /
   *  browser policy) must leave every docked terminal connected. On success
   *  the release is still synchronous, well before the popout's JS context
   *  boots and reconnects (PTYs stay alive server-side; the backend replays
   *  each session's scrollback to the new window). */
  const popOut = useCallback(() => {
    openTerminalPopout()
    if (!isTerminalPopoutOpen()) return // window.open vetoed — keep the dock live
    // The popout is its own window and cannot be fullscreen; drop the flag so the
    // dock is not left maximized (Return re-docks at the dragged size) and <main>
    // stops isolating while no dock panel is on screen.
    setTerminalFullscreen(false)
    for (const t of tabs) disposeTerminalConnection(t.id)
  }, [tabs])

  const tabListProps = {
    groups: [{ id: 'terminals', rows: tabs.map(t => ({ id: t.id, glyph: <TerminalSquare size={13} />, title: <TermTabRowTitle tab={t} /> })) }],
    currentId: activeId,
    onSelect: (id: string) => { if (id === activeId) reveal(id); else setActiveTab(id) },
    label: i18nT('pages.chat.sidePanel.all_tabs'),
    // The one place that closes every tab without a right-click or a long-press
    // on a chip, so phones have it too. With one tab its own × closes it, so
    // the action shows from two.
    footer: tabs.length >= 2 ? {
      label: i18nT('components.tabCloseMenu.close_all_terminals'),
      icon: <XSquare size={13} />,
      onSelect: () => closeTabs(tabs.map(tab => tab.id)),
      testId: 'terminal-tabs-close-all',
    } : undefined,
  }

  if (hydratePending) return null

  return (
    <div className="flex flex-col h-full min-h-0">
      {/* The popout window has no BottomTerminalPanel root, so the strip hosts
          the notice while an emptying close-all batch settles; if the popout is
          manually closed mid-wait, cleanup still clears persisted tabs. In the
          dock the root renders it. */}
      {variant === 'popout' && <TerminalCloseErrorNotice />}
      {confirmDialog}
      {/* Tab strip — same aesthetics as the activity-bar strip; drag chips
          horizontally to reorder (framer Reorder). */}
      <div className="flex items-center gap-1.5 h-10 shrink-0 pl-1 pr-1.5">
        {/* Wrapper for the edge cues: the fades anchor to this non-scrolling
            parent, not the scrolled Reorder.Group. min-w-0 lets the scroller
            shrink below its content like the group did. */}
        <div className="relative min-w-0 flex items-center" {...OWNS_SCROLL_X_PROPS}>
        <Reorder.Group
          ref={attachScroller}
          axis="x"
          values={tabs}
          onReorder={setTabsOrder}
          role="tablist"
          // 24px of scroll padding keeps a revealed tab clear of the w-6 edge
          // fades, and also contains the global 2px outline plus its 2px offset.
          // At either end of the scroll range the fade is not drawn.
          className="flex items-center gap-2 min-w-0 overflow-x-auto scrollbar-none scroll-px-6 list-none m-0 p-1"
        >
          {tabs.map((t, i) => (
            <DraggableTermTab
              key={t.id}
              tab={t}
              active={t.id === activeId}
              closing={closingIds.has(t.id)}
              // Hairline between adjacent chips, suppressed on both edges of
              // the active tab (its pill already delineates it).
              separator={i > 0 && t.id !== activeId && tabs[i - 1].id !== activeId}
              hintId={hintId}
              closeOthersDisabled={tabs.length === 1}
              closeRightDisabled={i === tabs.length - 1}
              onSelect={() => setActiveTab(t.id)}
              onClose={() => closeTabs([t.id])}
              onCloseOthers={() => closeTabs(tabs.filter(tab => tab.id !== t.id).map(tab => tab.id))}
              onCloseRight={() => closeTabs(tabs.slice(i + 1).map(tab => tab.id))}
              onCloseAll={() => closeTabs(tabs.map(tab => tab.id))}
              onEditingChange={onEditingChange}
            />
          ))}
        </Reorder.Group>
        {/* from-bg matches the strip's var(--bg) surface. A dragged chip's
            higher z-index stays above the cue on purpose. */}
        {edges.left && (
          <div aria-hidden="true" data-testid="terminal-tabs-cue-left" className="pointer-events-none absolute left-0 top-0 bottom-0 w-6 z-10 bg-gradient-to-r from-bg to-transparent" />
        )}
        {edges.right && (
          <div aria-hidden="true" data-testid="terminal-tabs-cue-right" className="pointer-events-none absolute right-0 top-0 bottom-0 w-6 z-10 bg-gradient-to-l from-bg to-transparent" />
        )}
        </div>
        {/* + opens a new terminal tab instantly (no menu). */}
        <button
          className="flex items-center justify-center w-7 h-7 rounded-md text-muted hover:text-text hover:bg-bg-hover transition-colors bg-transparent border-none cursor-pointer shrink-0"
          onClick={() => addTab(activeSlotProject)}
          title={i18nT('components.bottomTerminalPanel.new_terminal')}
          aria-label={i18nT('components.bottomTerminalPanel.new_terminal')}
        >
          <Plus size={15} />
        </button>
        {/* The popout has no More actions menu, so its tab list keeps the
            chevron beside +, without Close all (a chip's menu has it there). */}
        {variant === 'popout' && <AllTabsMenu {...tabListProps} footer={undefined} />}
        {variant === 'dock' ? (
          <div className="flex items-center gap-0.5 ml-auto shrink-0">
            {/* One menu for the dock: the tab list, the panel's actions, then
                Close all. A second chevron beside + read as a twin of Hide. */}
            <AllTabsMenu
              {...tabListProps}
              guideScope="menu:shell.terminal-more"
              guideProbe
              trigger={
                <button
                  className="flex items-center justify-center w-7 h-7 rounded-md text-muted hover:text-text hover:bg-bg-hover transition-colors bg-transparent border-none cursor-pointer shrink-0 data-[state=open]:bg-bg-hover data-[state=open]:text-text"
                  aria-label={i18nT('components.bottomTerminalPanel.more_actions')}
                  title={i18nT('components.bottomTerminalPanel.more_actions')}
                  data-testid="terminal-more-trigger"
                  {...uiLocation('shell.terminal-more')}
                >
                  <MoreHorizontal size={14} />
                </button>
              }
              onCloseAutoFocus={(e) => {
                // Find hands focus to the find bar's input: keep the menu from
                // restoring it to the trigger once its focus trap releases.
                if (!menuFindRef.current) return
                menuFindRef.current = false
                if (activeId && openTerminalSearch(activeId)) e.preventDefault()
              }}
            >
                {/* Find in the active terminal's scrollback. On Linux/Windows the
                    shell keeps Ctrl+F (readline forward-char, less/vim paging),
                    so this item and Ctrl+Shift+F are the ways in; macOS also has
                    Cmd+F. The keycap is keycap data, not copy (i18n-opaque). */}
                {activeId && (
                <DropdownMenuItem onSelect={() => { menuFindRef.current = true }} data-testid="terminal-menu-find">
                  <Search size={13} className="shrink-0" />
                  {i18nT('components.bottomTerminalPanel.find')}
                  <span aria-hidden="true" data-i18n-opaque="" data-testid="terminal-find-shortcut" className="ml-auto pl-4 text-[11px] leading-none text-muted">
                    {findKeycap(isMac)}
                  </span>
                </DropdownMenuItem>
                )}
                {/* The active terminal's whole scrollback; its pane says
                    whether the copy landed. */}
                {activeId && (
                <DropdownMenuItem onSelect={() => copyTerminalOutput(activeId)} data-testid="terminal-menu-copy-all">
                  <Copy size={13} className="shrink-0" />
                  {i18nT('components.bottomTerminalPanel.copy_all_output')}
                </DropdownMenuItem>
                )}
                <DropdownMenuItem onSelect={toggleTerminalPosition} {...uiLocation('shell.terminal-more.position')}>
                  {position === 'bottom' ? <PanelRight size={13} className="shrink-0" /> : <PanelBottom size={13} className="shrink-0" />}
                  {position === 'bottom' ? i18nT('components.bottomTerminalPanel.move_panel_to_right') : i18nT('components.bottomTerminalPanel.move_panel_to_bottom')}
                </DropdownMenuItem>
                {/* Fullscreen is a menu row so the header keeps Hide one click
                    away (the row holds two buttons: More actions + Hide).
                    While fullscreen the header's slot becomes Exit fullscreen,
                    so this row only goes in. The macOS chord is keycap data,
                    not copy (i18n-opaque); Linux/Windows have none, since
                    Ctrl+Shift+F is find there. */}
                {fullscreenAllowed && !fullscreen && (
                <DropdownMenuItem onSelect={toggleTerminalFullscreen} data-testid="terminal-menu-fullscreen">
                  <Maximize2 size={13} className="shrink-0" />
                  {i18nT('components.bottomTerminalPanel.fullscreen')}
                  {fullscreenShortcut && (
                  <span aria-hidden="true" data-i18n-opaque="" data-testid="terminal-fullscreen-shortcut" className="ml-auto pl-4 text-[11px] leading-none text-muted">
                    {fullscreenShortcut}
                  </span>
                  )}
                </DropdownMenuItem>
                )}
                <DropdownMenuItem onSelect={popOut}>
                  <PictureInPicture2 size={13} className="shrink-0" />
                  {i18nT('components.bottomTerminalPanel.pop_out_to_window')}
                </DropdownMenuItem>
                {/* Hide is also a menu row, so it sits beside the panel's
                    other actions and stays reachable while fullscreen, when
                    the header's slot is Exit fullscreen. */}
                {fullscreenAllowed && (
                <DropdownMenuItem onSelect={() => closeBottomTerminal()} data-testid="terminal-menu-hide">
                  <EyeOff size={13} className="shrink-0" />
                  {i18nT('components.bottomTerminalPanel.hide_terminal_panel')}
                </DropdownMenuItem>
                )}
            </AllTabsMenu>
            {/* The header's second slot: Hide, one click. While fullscreen
                covers the content area it is Exit fullscreen instead, because
                Linux/Windows have no fullscreen chord and the way out must be
                visible. Same element in both states, so focus stays on it.
                Hide is icon-only like More actions: the eye-slash reads as
                "hide" on its own, and title + aria-label carry the name. */}
            {fullscreen && fullscreenAllowed ? (
            <button
              className="flex items-center gap-1.5 h-7 px-2 rounded-md text-[12px] text-muted hover:text-text hover:bg-bg-hover transition-colors bg-transparent border-none cursor-pointer shrink-0 whitespace-nowrap"
              onClick={() => setTerminalFullscreen(false)}
              // Claim the advertised chord so the global ⇧⌘F binding skips it.
              onKeyDown={e => {
                if (terminalChord(e, isMac) !== 'fullscreen') return
                e.preventDefault()
                setTerminalFullscreen(false)
              }}
              title={exitFullscreenTitle}
              aria-label={i18nT('components.bottomTerminalPanel.exit_fullscreen')}
              aria-keyshortcuts={fullscreenAriaKeyshortcuts(isMac)}
              data-testid="terminal-exit-fullscreen"
            >
              <Minimize2 size={13} aria-hidden="true" />
              {i18nT('components.bottomTerminalPanel.exit_fullscreen')}
            </button>
            ) : (
            <button
              className="flex items-center justify-center w-7 h-7 rounded-md text-muted hover:text-text hover:bg-bg-hover transition-colors bg-transparent border-none cursor-pointer shrink-0"
              // A double-click on Exit fullscreen lands its second click here
              // (same element); only a fresh click hides the panel.
              onClick={e => { if (e.detail <= 1) closeBottomTerminal() }}
              title={i18nT('components.bottomTerminalPanel.hide_terminal_panel')}
              aria-label={i18nT('components.bottomTerminalPanel.hide_terminal_panel')}
              data-testid="terminal-hide"
            >
              <EyeOff size={14} aria-hidden="true" />
            </button>
            )}
          </div>
        ) : (
          <button
            className="flex items-center gap-1.5 h-7 px-2.5 ml-auto rounded-md text-[12px] text-muted hover:text-text hover:bg-bg-hover transition-colors bg-transparent border-none cursor-pointer shrink-0"
            onClick={returnSelfToMain}
            title={i18nT('pages.terminalPopoutFrame.return_to_main_window_and_close_this_popout')}
            aria-label={i18nT('pages.terminalPopoutFrame.return_to_main_window_and_close_this_popout')}
          >
            <PictureInPicture2 size={13} /> {i18nT('pages.terminalPopoutFrame.return')}
          </button>
        )}
      </div>
      {/* Body — every terminal stays mounted (hidden when inactive) so the
          xterm session + scrollback survive tab switches. */}
      <div className="flex-1 min-h-0 relative">
        {/* Visible save/cancel helper for the name editor, shown only while one
            is open. It sits here, not in the tablist: that strip is a
            horizontal scroller (so it would clip anything hung below a chip)
            and at 320px has no width to spare. Overlaid rather than stacked so
            the shell keeps its size — a rename must not refit or resize the
            PTY. Keyed by `hintId`, it is the editor's aria-describedby target. */}
        {editingCount > 0 && (
          <p
            id={hintId}
            data-testid="terminal-rename-hint"
            className="absolute inset-x-0 top-0 z-10 m-0 px-3 py-1 text-[11.5px] leading-snug text-muted bg-bg-elevated border-b border-border shadow-sm"
          >
            {i18nT('terminalTab.edit_hint')}
          </p>
        )}
        {tabs.map(t => (
          <div key={t.id} className="absolute inset-0" style={{ display: t.id === activeId ? 'block' : 'none' }}>
            <CliPanel
              sessionId={t.id}
              cwd={t.cwd}
              chatSlot={t.chatSlot}
              visible={t.id === activeId}
              deferOpen={deferOpen}
              // Only the docked panel can go fullscreen; the popout is already
              // its own window, and a chat side-panel terminal (which renders
              // CliPanel without this prop) must not maximize the unrelated dock.
              // Gated off on mobile, where fullscreen is unavailable.
              onToggleFullscreen={variant === 'dock' && fullscreenAllowed ? toggleTerminalFullscreen : undefined}
            />
          </div>
        ))}
      </div>
    </div>
  )
}

/**
 * Main-window stand-in while the panel lives in the popout window — a slim
 * docked bar making the detached state visible with EXPLICIT controls
 * (mirroring the chat-popout bring-back affordance): focus the popout, or
 * close it and re-dock the panel here. No timing heuristics — a refused
 * programmatic focus is a silent no-op, never a destructive re-dock.
 *
 * It also keeps this window's hands off the PTY sockets the popout owns:
 * release runs on every tab-list change (a chat terminal adopted into the
 * popped-out panel would otherwise leave its old socket held here) — release
 * is idempotent, and the PTYs themselves stay alive server-side.
 */
export function TerminalDetachedBar() {
  const { tabs } = useBottomTerminal()
  useEffect(() => {
    for (const t of tabs) disposeTerminalConnection(t.id)
  }, [tabs])
  return (
    <div className="shrink-0 flex items-center gap-2 h-9 px-3 border-t border-border bg-bg text-[12.5px] text-muted">
      <TerminalSquare size={13} className="shrink-0 opacity-80" />
      <span className="min-w-0 truncate">{i18nT('components.bottomTerminalPanel.terminal_is_in_its_own_window')}</span>
      <div className="flex items-center gap-1.5 ml-auto shrink-0">
        <button
          className="h-6 px-2 rounded-md text-[12px] text-muted hover:text-text hover:bg-bg-hover transition-colors bg-transparent border-none cursor-pointer"
          onClick={() => focusTerminalPopout()}
        >
          {i18nT('components.bottomTerminalPanel.focus_popout')}
        </button>
        <button
          className="h-6 px-2 rounded-md text-[12px] text-muted hover:text-text hover:bg-bg-hover transition-colors bg-transparent border-none cursor-pointer"
          onClick={() => {
            bringBackTerminalPopout()
            // `open` is per window. "Return" means re-dock HERE, so this window
            // opens its own panel. Every other main window yields its flag on
            // the bring-back message (terminalPopout.ts), so one dock comes back.
            openBottomTerminal()
          }}
        >
          {i18nT('pages.terminalPopoutFrame.return')}
        </button>
      </div>
    </div>
  )
}

/**
 * App-wide docked terminal panel. Toggled from the sidebar Terminal icon
 * (App.tsx), it spans the whole app (below or beside the routed <main>)
 * depending on `position`. A terminals-only tab view: each tab is a
 * single-session CliPanel bound to a PTY in terminalRegistry — so
 * hiding/reopening the panel, switching tabs, or navigating routes keeps every
 * shell warm. Only closing an individual tab kills its PTY.
 */
export default function BottomTerminalPanel() {
  const { open, fullscreen, height, width, position, tabs, activeId } = useBottomTerminal()
  // No exit can complete for a panel that mounts closed (the close happened
  // while it was unmounted) or one cut short by unmounting, so release the
  // reserved width on both.
  useLayoutEffect(() => {
    if (!isBottomTerminalOpen()) releaseRightDockExit()
    return releaseRightDockExit
  }, [])
  // On a phone, a tab restored from an earlier visit has no xterm yet, and
  // building it is the largest block of work in the tap that opens the dock.
  // Build it off screen while the app is idle, only when such a tab exists:
  // someone who never opens a terminal pays nothing.
  const isMobile = useIsMobile()
  const hydratePending = useTerminalHydratePending()
  useEffect(() => {
    if (!isMobile || open || hydratePending || !activeId || !tabs.some(t => t.id === activeId)) return
    return whenIdle(() => prewarmTerminal(activeId, window.innerWidth, height))
  }, [isMobile, open, hydratePending, activeId, tabs, height])
  // Also on a phone, the terminal's code must be loaded before the tap that
  // opens a first terminal: its focus stand-in raises the keyboard only when it
  // takes focus inside that tap (see LazyCliPanel).
  useEffect(() => (isMobile ? whenIdle(preloadTerminal) : undefined), [isMobile])
  const [dragging, setDragging] = useState(false)
  // The docked panel's guide scope (`shell.terminal-panel`), reported from
  // outside its `open` guard so "closed" is said while it is hidden.
  useGuideRevealScope('shell.terminal-panel', open)

  const isRight = position === 'right'

  /* ── Top grip resize (drag up → taller, for bottom position) ── */
  const startHRef = useRef(0)
  const gripResizeBottom = usePointerDrag({
    threshold: 0,
    onStart: () => {
      startHRef.current = height
      setDragging(true)
      document.body.style.userSelect = 'none'
      document.body.style.cursor = 'row-resize'
    },
    onMove: ({ dy }) => {
      const maxH = Math.round(window.innerHeight * MAX_VH)
      setBottomTerminalHeight(Math.min(maxH, startHRef.current - dy))
    },
    onEnd: () => {
      setDragging(false)
      document.body.style.userSelect = ''
      document.body.style.cursor = ''
    },
  })

  /* ── Left grip resize (drag left → wider, for right position) ── */
  const startWRef = useRef(0)
  const gripResizeRight = usePointerDrag({
    threshold: 0,
    onStart: () => {
      startWRef.current = width
      setDragging(true)
      document.body.style.userSelect = 'none'
      document.body.style.cursor = 'col-resize'
    },
    onMove: ({ dx }) => {
      // Grip is at the panel LEFT, so dragging LEFT (dx < 0) grows the panel.
      const maxW = Math.round(window.innerWidth * MAX_VW)
      setBottomTerminalWidth(Math.min(maxW, Math.max(MIN_WIDTH, startWRef.current - dx)))
    },
    onEnd: () => {
      setDragging(false)
      document.body.style.userSelect = ''
      document.body.style.cursor = ''
    },
  })

  // Safety: restore body styles if unmounted mid-drag.
  useEffect(() => () => {
    document.body.style.userSelect = ''
    document.body.style.cursor = ''
  }, [])

  // Orientation-parameterized layout: one tree, axis-driven props.
  const grip = isRight ? gripResizeRight : gripResizeBottom
  // Fullscreen fills the dashboard CONTENT area, not the window: the panel's
  // flex wrapper (App.tsx, shared with <main>) is made `relative`, and the
  // fullscreen panel is `absolute inset-0` over it. That wrapper is the content
  // row — viewport minus the 42px top bar, minus the nav rail when docked right
  // — so this cannot clip the bottom/right off-screen the way a window pixel
  // extent did, and it tracks the wrapper on resize with no listener. The grip
  // size is untouched, so exiting restores it.
  const dimension = isRight ? width : height
  const axis = isRight ? 'width' : 'height'
  const motionProp = isRight ? { width: dimension } : { height: dimension }
  const motionKey = isRight ? 'right-terminal' : 'bottom-terminal'
  // A bottom-docked terminal being typed into rises above the on-screen
  // keyboard instead of relying on Safari's focus pan (see useKeyboardLift).
  // Measured on the wrapper that takes the lift as padding, so the lift does
  // not move the measured edge.
  const liftRef = useRef<HTMLDivElement>(null)
  const panelRef = useRef<HTMLDivElement>(null)
  const keyboardLift = useKeyboardLift(liftRef, open && !isRight)
  // A terminal opened for the first time waits until the slide is over before
  // xterm builds itself (see CliPanel's `deferOpen`), so the slide, and a
  // drawer the same tap closes (it settles before the slide does), run without
  // that work in their frames. The ceiling lets go even if no
  // animation-complete ever arrives. Reset on CLOSE, not on open, so the
  // render that opens the dock already holds the terminal.
  const [settled, setSettled] = useState(false)
  useEffect(() => {
    if (!open) { setSettled(false); return }
    const cap = window.setTimeout(() => setSettled(true), SETTLE_CEILING_MS)
    return () => window.clearTimeout(cap)
  }, [open])
  // The exit animation completes too, after the close reset: only the slide
  // IN may let a held terminal open.
  const openRef = useRef(open)
  openRef.current = open
  // Announce the bottom slide (panelSlide) so the transcript keeps its place each frame.
  const [sliding, setSliding] = useState(false)
  const [prevOpen, setPrevOpen] = useState(open)
  if (open !== prevOpen) {
    setPrevOpen(open)
    setSliding(!isRight && !fullscreen)
  }
  useLayoutEffect(() => (sliding ? beginPanelSlide() : undefined), [sliding])
  useEffect(() => {
    if (!sliding) return
    const cap = window.setTimeout(() => setSliding(false), SETTLE_CEILING_MS)
    return () => window.clearTimeout(cap)
  }, [sliding])
  const onSlideComplete = useCallback(() => { setSliding(false); if (openRef.current) setSettled(true) }, [])

  return (
    <>
      {/* Outside the `open` guard on purpose: this root stays mounted while the
          panel is hidden, so a delete rejected AFTER the last tab closed still
          has a surface to land on. */}
      <TerminalCloseErrorNotice />
      {/* The keyboard lift is bottom padding on this always-mounted wrapper:
          the whole column (chat pane, its composer, this panel) gives the
          keyboard its band, so the composer lands above the terminal instead
          of over it. When the band leaves less room than the panel's height,
          the panel shrinks (min-h-0) instead of running under the keyboard. */}
      <div
        ref={liftRef}
        className={isRight ? 'shrink-0 flex' : 'flex flex-col min-h-0'}
        style={keyboardLift > 0 ? { paddingBottom: keyboardLift } : undefined}
      >
      <AnimatePresence initial={false} onExitComplete={() => { setSliding(false); releaseRightDockExit() }}>
      {open && (
        <motion.div
          key={motionKey}
          ref={panelRef}
          data-testid="bottom-terminal-panel"
          className={`overflow-hidden bg-bg ${fullscreen ? 'absolute inset-0 z-[51]' : isRight ? 'shrink-0' : 'min-h-0'} ${isRight ? 'border-l border-border' : 'border-t border-border'}`}
          /* Both docks animate their outer extent so the content beside them
             reflows with the slide, while the inner column keeps a fixed size
             so xterm never refits mid-slide. In fullscreen the element starts
             AND stays at the full axis extent (100%, no slide): framer-motion
             animates a key that is dropped from `animate` back to `initial`,
             and a 0 or grip-sized inline width/height would override the
             `absolute inset-0` sizing (also on a position change, which
             remounts a fresh element via motionKey). */
          initial={fullscreen ? { [axis]: '100%' } : { [axis]: 0 }}
          animate={fullscreen ? { [axis]: '100%' } : motionProp}
          // A fullscreen bottom dock is pinned at both edges, so a height collapse would shrink it upward.
          variants={{ gone: isRight || !fullscreen ? { [axis]: 0 } : { y: dimension } }}
          exit="gone"
          transition={{ duration: dragging ? 0 : 0.22, ease: 'easeOut' }}
          onAnimationComplete={onSlideComplete}
          style={{ willChange: axis }}
        >
          <motion.div
            className={isRight ? 'flex flex-row h-full' : 'flex flex-col h-full'}
            // Bottom: fixed height while sliding, then 100% so the column (a keyboard band) can still shrink it.
            style={fullscreen ? { height: '100%', width: '100%' } : isRight ? motionProp : { height: settled ? '100%' : dimension }}
            variants={!isRight && !fullscreen ? { gone: { height: dimension, transition: { duration: 0 } } } : undefined}
          >
            {!fullscreen && (
            <div
              {...grip}
              className={`relative shrink-0 group/drag ${isRight ? 'w-[6px] cursor-col-resize' : 'h-[6px] cursor-row-resize'}`}
              style={{ touchAction: 'none' }}
              role="separator"
              aria-orientation={isRight ? 'vertical' : 'horizontal'}
              aria-label={i18nT('components.bottomTerminalPanel.resize_terminal_panel')}
            >
              {/* group-active: a pressed style is what makes Chromium treat the grip as a touch target */}
              <div className={`absolute transition-colors duration-200 group-active/drag:bg-accent-hover ${
                isRight
                  ? `inset-y-0 left-0 w-[2px] ${dragging ? 'bg-accent' : 'bg-transparent group-hover/drag:bg-accent'}`
                  : `inset-x-0 top-0 h-[2px] ${dragging ? 'bg-accent' : 'bg-transparent group-hover/drag:bg-accent'}`
              }`} />
            </div>
            )}
            <div className={isRight ? 'flex-1 min-w-0 min-h-0' : 'flex-1 min-h-0'}>
              <TerminalTabsView variant="dock" deferOpen={!settled} />
            </div>
          </motion.div>
        </motion.div>
      )}
      </AnimatePresence>
      </div>
    </>
  )
}
