import { useEffect, useState, useRef, useMemo, useCallback, type Dispatch, type SetStateAction, type MutableRefObject } from 'react'
import type { HoverIntent } from '../../../hooks/useHoverIntent'
import type { useSteerDelivery } from './turnActions'
import { useAppSelector, type AppDispatch } from '../../../store'
import type { ChatSlot, ChatFolder } from '../../../types'
import { openActivityPanel, createSlot, deleteSlot, requestSlotFolderOpen, setSidePanelAlwaysOpen } from '../../../store/chatSlice'
import { safeGetItem, safeSetItem } from '../../../utils/safeStorage'
import { notePanelShown } from '../../../hooks/usePanelTabs'
import type { useChatPageResourcesController } from '../useChatPageResourcesController'
import type { useComposerChips } from './composerChips'
import type { MemoryMode } from '../../../components/MemoryModeChip'
import { anchorForSlot, sessionSlots, loadLayout } from '../../../hooks/splitLayoutStore'
import type { SplitDir } from '../../../hooks/useSessionGrid'
import { sidePanelFillWidth } from '../SidePanel'
import { useSidePanelDock } from '../../../hooks/useSidePanelDock'
import { parseStoredSidebarWidth, SIDEBAR_MAX } from '../sidebarWidth'
import { focusComposerAfter, focusComposer } from '../composerFocus'
import { resolveFolderAgent, resolveFolderProjectDir, isStaleProjectDirError } from '../../../utils/folderAgent'
import { PanelLeftLight, PanelLeftSolid } from '../../../components/icons/panels'
import { sidePanelDockMotion } from '../sidePanelMount'
import { errMessage } from '../../../utils/thunkError'
import { isSplitChord } from '../../../hooks/splitChord'
import { memorySwitchTimeoutMs } from '../../../utils/memorySwitchTimeout'
import { forgetSlotSuccession } from '../../../utils/slotSuccession'
import type { MemorySwitchContext } from '../memoryModeSwitch'
import { carryComposerDraft } from '../composerDraftCarry'
import { crewWindowShown } from '../crew-window/crewWindowStore'
import { useFolderCrewRouter, useStartCrewChat } from '../../../hooks/folderCrew'
import { i18nT } from '../../../i18n/t'
import { uiLocation } from '../../../uiLocations/uiLocation'

interface PaneLayoutStateOptions {
  embedMode?: 'chat' | 'sessions'
  dispatch: AppDispatch
  slots: ChatSlot[]
  activeSlot: string | null
  autoOpenGitPanel: boolean
  autoOpenGitPanelKnown: boolean
  setSplitMode: Dispatch<SetStateAction<boolean>>
  splitMode: boolean
  setSplitAnchor: Dispatch<SetStateAction<string | null>>
  tabsCtl: ReturnType<typeof useChatPageResourcesController>['tabsCtl']
  splitFeatureEnabled: boolean
  _slotProject: string
  projectGit: ReturnType<typeof useComposerChips>['projectGit']
  projectGitError: boolean
  embedded?: boolean
  /** A popped-out chat window: rendered `embedded`, but a full chat page in its own window. */
  popout?: boolean
  isMobile: boolean
  sidePanelAlwaysOpen: boolean
  sidePanelAlwaysOpenKnown: boolean
  activityOpen: boolean
}

/**
 * The pane's layout state: the opt-in Git panel auto-open, the sessions sidebar's
 * pinned / width / drag state and the side panel's dock, the title rename editor, and
 * split view (enter, the persisted split the active session belongs to, auto-enter on
 * its anchor, and the Cmd/Ctrl+D shortcut).
 *
 * Called from ChatPage at the position its statements held, so React registers its effects in the same order.
 */
export function usePaneLayoutState({
  embedMode, dispatch, slots, activeSlot, autoOpenGitPanel, autoOpenGitPanelKnown, setSplitMode, splitMode, setSplitAnchor, tabsCtl, splitFeatureEnabled, _slotProject, projectGit, projectGitError, embedded, popout, isMobile, sidePanelAlwaysOpen, sidePanelAlwaysOpenKnown, activityOpen,
}: PaneLayoutStateOptions) {
  // Keep side panel open (dashboard.side_panel_always_open). The full chat page
  // and a popped-out chat window turn it on. An embedded companion chat (an
  // artifact's or an app's companion column) turns it off, so the chats it
  // enters keep their own saved panel choice in a column too narrow for the
  // panel. A popout renders `embedded` too, but it is a whole chat page in its
  // own window. Off on a phone as well, where the panel covers the chat.
  // The store opens the current chat's panel when the setting itself turns on,
  // and reopens a panel a phone or embed flip closed when that flip turns back
  // on. It does not reopen a panel the user closed. The store keeps its
  // own copy of `setting`, because the setting turns on in Settings, a route
  // that unmounts this page, and the page mounts again with the new value
  // already in its config cache. A companion chat sends no `setting`: a
  // companion column opened on the way back from Settings must not use up a
  // turn-on the full chat page has not seen yet.
  const companionEmbed = !!embedded && !popout
  useEffect(() => {
    // Nothing to report until the dashboard config read has returned data. A
    // pending or failed read reads the setting as off, and the store would keep
    // that off as the user's setting: the read's later answer would then look
    // like a turn-on and open a panel the user closed meanwhile. With no report,
    // a toggle made first still keeps that answer from opening the panel (see
    // `sidePanelAlwaysOpenSetting`).
    if (!sidePanelAlwaysOpenKnown) return
    dispatch(setSidePanelAlwaysOpen({ on: !companionEmbed && sidePanelAlwaysOpen && !isMobile, setting: companionEmbed ? undefined : sidePanelAlwaysOpen }))
  }, [dispatch, companionEmbed, sidePanelAlwaysOpen, isMobile, sidePanelAlwaysOpenKnown])
  // Report the chat whose strip the side panel shows (null: none), so a show
  // ends when the panel closes or its chat changes. The report comes from this
  // page, not from the panel's own mount, so a panel remount (a resize
  // across the phone breakpoint) is not a new show and does
  // not move Pin Summary's tab. usePanelTabs keeps the last report (see
  // notePanelShown), so this page mounting again on the same chat ends nothing,
  // and a chat change made while it was unmounted ends the old chat's show.
  useEffect(() => {
    notePanelShown(activityOpen && activeSlot ? activeSlot : null)
  }, [activityOpen, activeSlot])
  // Auto-open the Git panel when the slot has a project dir that is a git repo.
  // OPT-IN (dashboard.auto_open_git_panel, default off) because the marker below
  // cannot make this the once-per-project nudge it reads like: a new slot inherits
  // `dashboard.default_project`, so keying on slot+path re-fires for every new
  // chat in the same repo — forever. The Git TAB is still created unconditionally
  // (same as the folder tab below), so the panel is one click away when off.
  useEffect(() => {
    if (!activeSlot || !_slotProject || projectGitError) return
    if (!projectGit?.repo) return
    // Do not consume the marker before the opt-in's value is known — see
    // `autoOpenGitPanelKnown`.
    if (!autoOpenGitPanelKnown) return
    const key = `mc-git-panel-opened:${activeSlot}:${_slotProject}`
    if (safeGetItem(key)) return
    // If the marker cannot be persisted, skip the auto-open entirely: opening
    // changes tabsCtl, which re-runs this effect, and an absent marker would
    // make it open again forever. safeSetItem reports whether the write landed
    // (after reclaiming a disposable tier if the quota was full), so the guard
    // is the return value rather than a caught throw.
    if (!safeSetItem(key, '1')) return
    // Without the Auto-Open Git setting the tab is only created for discovery,
    // so it is automatic: it neither stops Pin Summary's landing nor takes the
    // focus from a Summary the landing chose. A conductor mode chat keeps the
    // Board (or the tab the person picked) in front either way.
    tabsCtl.openView('git', { automatic: !autoOpenGitPanel || tabsCtl.boardFirst })
    if (autoOpenGitPanel) dispatch(openActivityPanel())
  }, [activeSlot, _slotProject, projectGit?.repo, projectGitError, tabsCtl, dispatch, autoOpenGitPanel, autoOpenGitPanelKnown])

  const [sidebarPinned, setSidebarPinned] = useState(() => safeGetItem('mc-sidebar-pinned') !== 'false')
  const sidebarPinnedRef = useRef(sidebarPinned)
  sidebarPinnedRef.current = sidebarPinned
  // Pre-focus session-list state while the Web Preview expand mode auto-hides
  // it, so exiting focus mode restores what the user had. null = focus mode is
  // not the reason the list is hidden (the user owns the state).
  const sidebarAutoHidden = useRef<boolean | null>(null)
  const [sidePanelDock] = useSidePanelDock()
  // Recomputed on every dock flip: the wrapper keeps one React key across the
  // flip, so both axes have to stay named or the flipped-away one gets driven
  // back to its base (see sidePanelDockMotion).
  const sidePanelDockAnim = useMemo(() => sidePanelDockMotion(sidePanelDock), [sidePanelDock])
  // The width ChatSidebar reports it paints at (see effectiveSidebarWidth).
  // Until it reports, read the stored width as the list views cap it: the
  // sidebar's first layout effect corrects it before the frame paints.
  const [sidebarWidth, setSidebarWidth] = useState(() =>
    Math.min(parseStoredSidebarWidth(safeGetItem('mc-sidebar-width')) ?? 260, SIDEBAR_MAX))
  const [sidebarDragging, setSidebarDragging] = useState(false)
  // Pinned to the slot the rename opened on: activeSlot moves the instant the user
  // switches sessions, and a live-resolved commit would rename the wrong session.
  const [editingTitleSlot, setEditingTitleSlot] = useState<string | null>(null)
  const editingTitle = editingTitleSlot !== null && editingTitleSlot === activeSlot
  // Leaving abandons the draft. The pin alone closes the editor but keeps it, so a
  // return would revive stale text and a blur could overwrite a newer title.
  useEffect(() => { setEditingTitleSlot(null) }, [activeSlot])
  // Which side of the anchor the next split view seeds its new pane on. Every
  // enterSplit sets it, so one entry never carries into the next.
  const [splitSeedDir, setSplitSeedDir] = useState<SplitDir>('right')
  // Native session grid "split mode": an in-place tiling of the chat surface (NOT an
  // overlay). The flag is EPHEMERAL per mount — nav/refresh lands on single chat —
  // but the LAYOUT persists per anchor slot (splitLayoutStore). So a split is
  // preserved across navigation, and a member session opened on its own shows single
  // chat plus an "in split" badge that re-enters it (β model). `splitAnchor` is the
  // slot whose split we're showing (the one ⌘D'd from, or the badge's target).
  // enterSplit opens Split View for `anchor`: SessionGridView restores anchor's saved
  // layout if one exists, else seeds [anchor | placeholder] with the placeholder
  // beside `anchor` ('right', the default) or below it ('down'). Closing back down to a
  // single session dissolves the layout and collapses to native chat (onCollapse).
  const enterSplit = useCallback((anchor: string | null, dir: SplitDir = 'right') => {
    setSplitAnchor(anchor)
    setSplitSeedDir(dir)
    setSplitMode(true)
  }, [setSplitAnchor, setSplitMode])
  // Anchor of the persisted split the active session belongs to (>= 2 live sessions),
  // or null — drives the "in split" badge in single chat. Validated against live
  // slots so a stale layout (a member was deleted) never shows a dead badge.
  const splitAnchorForActive = useMemo(() => {
    if (!splitFeatureEnabled || splitMode || !activeSlot) return null
    const anchor = anchorForSlot(activeSlot)
    if (!anchor) return null
    const liveKeys = new Set(slots.map((s) => s.key))
    return sessionSlots(loadLayout(anchor)).filter((k) => liveKeys.has(k)).length >= 2 ? anchor : null
  }, [splitFeatureEnabled, splitMode, activeSlot, slots])
  // True when the active session IS the anchor of its live persisted split (the slot
  // ⌘D was originally pressed from). The anchor's natural view IS its split, so we
  // auto-open it (no badge, no extra click); non-anchor members stay single chat + badge.
  const activeIsSplitAnchor = splitAnchorForActive !== null && splitAnchorForActive === activeSlot
  // Auto-enter split when you land on its anchor. Gated on splitMode being off (so we
  // don't fight an in-progress exit) and on a resolved activeSlot + real >=2-member live
  // layout (so a fresh refresh never seeds an orphan pane).
  // Members never auto-enter; closing a split to 1 dissolves the layout so there's no loop.
  useEffect(() => {
    if (embedMode || splitMode || !activeIsSplitAnchor) return
    enterSplit(splitAnchorForActive)
  }, [embedMode, splitMode, activeIsSplitAnchor, splitAnchorForActive, enterSplit])
  // ⌘D / Ctrl+D enters split mode from single chat (splitting the current session).
  // Inside split mode the grid (SessionGridView) owns ⌘D = split the focused pane.
  useEffect(() => {
    if (embedMode) return
    const onKey = (e: KeyboardEvent) => {
      if (isSplitChord(e)) {
        // A crew window covers the pane: never split the hidden local session.
        if (!splitFeatureEnabled || splitMode || !activeSlot || crewWindowShown()) return
        e.preventDefault()
        enterSplit(activeSlot)
      }
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [embedMode, splitMode, enterSplit, splitFeatureEnabled, activeSlot])
  return {
    sidebarPinned, setSidebarPinned, sidebarPinnedRef, sidebarAutoHidden, sidePanelDock, sidePanelDockAnim, sidebarWidth, setSidebarWidth, sidebarDragging, setSidebarDragging, setEditingTitleSlot,
    editingTitle, enterSplit, splitAnchorForActive, activeIsSplitAnchor, splitSeedDir,
  }
}

interface PanelLayoutOptions {
  mode?: string
  dispatch: AppDispatch
  isMobile: boolean
  filteredSlots: ChatSlot[]
  /** True once a slot list has landed, so an empty `filteredSlots` means no sessions rather than not loaded yet. */
  slotsLoaded: boolean
  activeSlot: string | null
  isWelcomeState: boolean
  /** `status` marks a state, not a failure: drawn as a warn-tone status, no ask-agent. */
  showActionError: (message: string, title?: string, report?: undefined, status?: boolean, action?: { label: string; onClick: () => void }) => void
  /** Clears a status notice once its state is over (a crew chat that did start). */
  setActionError: ReturnType<typeof useSteerDelivery>['setActionError']
  /** Opens a crew session on an embedded page; unset elsewhere (the global crew window). */
  openPeerSession?: (instanceId: string, key: string) => void
  currentSlot: ChatSlot | undefined
  chatFolders: ChatFolder[]
  chatFoldersError: Error | null
  chatFoldersLoaded: boolean
  mobileNewSessionBusy: boolean
  mobileNewSessionInFlightRef: MutableRefObject<boolean>
  setMobileNewSessionBusy: Dispatch<SetStateAction<boolean>>
  setSidebarPinned: Dispatch<SetStateAction<boolean>>
  sidebarPinned: boolean
  railWidth: number
  winW: number
  effectiveSidebarWidth: number
  mobileSessions: boolean
  openSidebar: () => void
  closeSidebar: () => void
  previewExpanded: boolean
  sidebarOpen: boolean
  flyout: HoverIntent
  /** The composer state a memory-mode switch carries into the replacement session. */
  memorySwitch: Omit<MemorySwitchContext, 'dispatch' | 'slot' | 'mode' | 'showActionError'> & {
    /** Held true for the whole switch; the upload paths read it synchronously. */
    lockRef: MutableRefObject<boolean>
  }
}

/**
 * The flyout's New action, the side panel's reserve / maximised / fill widths, the
 * phone's sessions toggles and its "new chat here" item, and the composer's
 * memory-mode chip.
 *
 * Called from ChatPage at the position its statements held, so React registers its effects in the same order.
 */
export function usePanelLayout({
  mode, dispatch, isMobile, filteredSlots, slotsLoaded, activeSlot, isWelcomeState, showActionError, setActionError, openPeerSession, currentSlot, chatFolders, chatFoldersError, chatFoldersLoaded, mobileNewSessionBusy,
  mobileNewSessionInFlightRef, setMobileNewSessionBusy, setSidebarPinned, sidebarPinned, railWidth, winW, effectiveSidebarWidth, mobileSessions, openSidebar, closeSidebar, previewExpanded,
  sidebarOpen, flyout, memorySwitch,
}: PanelLayoutOptions) {
  const flyoutNew = useCallback(() => {
    flyout.close()
    // `focusComposerAfter`, not a bare dispatch + rAF: there is one composer and
    // it is bound to the ACTIVE slot, so focusing before creation fulfils puts
    // the caret on the old session and loses whatever is typed. See the module.
    // Agent-less: the server stamps the default custom agent (a template).
    const created = dispatch(createSlot({ mode: mode || '', defaultFolder: true, crewModeDefault: true, previousProject: true })).unwrap()
    focusComposerAfter(created)
    // A failed create must not be a silent no-op: `createSlot.rejected` only
    // clears the pending flag and `focusComposerAfter` swallows the rejection
    // (it only governs focus), so without this the flyout New would fail with
    // no visible notice (errors-use-error-notice). Only an `ApiError`'s message
    // is user-facing copy — `apiFailure` builds it with `friendlyErrText`, which
    // unwraps the backend's `{ error | detail | message }`. Anything else is a
    // raw thrown exception (a `fetch` TypeError, an unexpected throw) whose
    // `.message` is developer text, so it falls back to a readable sentence
    // rather than being shown verbatim. The create thunk throws rather than
    // `rejectWithValue`, so `createAsyncThunk` serializes the error and
    // `unwrap()` rejects with a plain object — the `ApiError` CLASS is gone by
    // here (see utils/thunkError). The serializer keeps string fields, so the
    // one-safe check is the surviving `name`, exactly as `isMissingSlotError`
    // duck-types on the status; `instanceof ApiError` would be false even for a
    // real backend refusal.
    void created.catch((error: unknown) => {
      const fromApi = typeof error === 'object' && error !== null
        && (error as { name?: unknown }).name === 'ApiError'
      showActionError(
        (fromApi && errMessage(error))
          || i18nT('pages.chatPage.could_not_start_a_new_session'),
      )
    })
  }, [dispatch, mode, flyout, showActionError])

  // Force the list open when there is nothing in it, so a user with no sessions
  // still has the surface that creates one. Waits for the first slot list to
  // land: on a page load the list is empty until then, and that is not "no
  // sessions". The forced open is live only and never persisted, so a stored
  // 'false' survives it and only a user toggle writes `mc-sidebar-pinned`.
  // Skipped while expand mode owns the hidden state: re-pinning there would
  // fight the auto-hide.
  useEffect(() => {
    if (slotsLoaded && filteredSlots.length === 0 && !sidebarPinned && !previewExpanded) {
      setSidebarPinned(true)
    }
  }, [slotsLoaded, filteredSlots.length, sidebarPinned, previewExpanded, setSidebarPinned])

  // The panel takes its maximum only while the session list is actually hidden.
  // That maximum is measured against the header's reserve, which knows nothing
  // about the session list's width — so keeping it while the user reopens the
  // list inside expand mode pushes the chat pane below CHAT_PANE_MIN_W and clips
  // its content. Reverting to the normal width maths there costs the preview a
  // few hundred px in a state the user asked for by reopening the list.
  const panelMaximized = previewExpanded && !sidebarOpen

  // FILL vs BESIDE for the activity panel, decided from the width left for the
  // CHAT once the shell's hideable chrome is subtracted — the nav rail track and
  // the session sidebar (a shrink-0 flex sibling of exactly sidebarWidth; on
  // mobile its drawer is fixed-position and consumes no row width). Undefined =
  // beside. A px width = fill the chat column, squeezing the chat pane to zero
  // while the rail and sidebar stay exactly where they are.
  //
  // The panel's render PATH is unchanged either way, so crossing the threshold
  // never remounts it (no terminal re-attach, no Virtuoso churn) — only its
  // width changes. See sidePanelFillWidth for why this is loop-free.
  const panelFillWidth = sidePanelFillWidth({
    winW,
    railW: railWidth,
    sidebarW: !isMobile && sidebarOpen ? effectiveSidebarWidth : 0,
    isMobile,
  })

  // The mobile sessions toggle, rendered inline by whichever header owns the
  // surface's top-left: the single-chat title row, or in split view the grid's
  // top-left pane (SessionGridView `leading`). Mirrors the desktop toggle
  // exactly, state included: solid while the panel is hidden, light while it
  // is showing.
  const mobileSessionsToggle = (
    <button className="mc-touch-hit p-1 rounded-md text-muted hover:text-text cursor-pointer bg-transparent border-none pointer-events-auto shrink-0" onClick={() => mobileSessions ? closeSidebar() : openSidebar()} aria-label={i18nT('pages.chatPage.toggle_sessions')}>
      {mobileSessions ? <PanelLeftLight size={16} /> : <PanelLeftSolid size={16} />}
    </button>
  )
  /**
   * The same toggle for the shell's bar. `p-2` puts its 32px box at the bar's
   * 8px inset, so the glyph's ink lands on the 16px page gutter the nav logo
   * held before it (page-layout.md, "The title belongs to the content column").
   */
  const topbarSessionsToggle = (
    <button className="mc-touch-hit p-2 rounded-md text-text hover:text-text-strong hover:bg-bg-hover cursor-pointer bg-transparent border-none shrink-0" onClick={() => mobileSessions ? closeSidebar() : openSidebar()} aria-label={i18nT('pages.chatPage.toggle_sessions')} aria-expanded={mobileSessions} data-testid="mobile-topbar-sessions-toggle" {...uiLocation('chat.mobile-sessions-toggle')}>
      {mobileSessions ? <PanelLeftLight size={18} /> : <PanelLeftSolid size={18} />}
    </button>
  )

  // Mobile "new session here" (session menu item): creates a session in the SAME folder as
  // the one on screen, so starting a sibling chat does not require opening the
  // sessions drawer. Resolves agent and project like the drawer's folder "+"
  // (createChatInFolderMutation): nearest folder default_agent, then the global
  // default; nearest folder project_dir; the folder's own default_prompt;
  // a stale folder project dir gets the drawer's own message
  // (isStaleProjectDirError). The create itself stays here rather than in
  // createChatInFolderMutation on purpose: that mutation lives inside
  // ChatSidebar with board-column, tab and attempt state this button has none
  // of. An unfiled session creates an unfiled sibling, like the flyout's
  // New. A filed session waits for the folder list: resolving against a
  // pending or failed query would silently drop the folder's agent and project.
  const mobileNewFolderId = currentSlot?.folder_id || null
  const mobileNewFolder = mobileNewFolderId ? chatFolders.find(f => f.id === mobileNewFolderId) : undefined
  // Disabled only while the folder list is still loading, so a tap cannot
  // create the session before the folder's agent and project are known. Once
  // the list has settled the button is live: a failed load is reported on tap
  // (instead of leaving a dead button a touch user gets no tooltip for), and a
  // folder id that no longer names a folder is treated as unfiled, the way the
  // drawer files such a session.
  const mobileNewSessionReady = !mobileNewFolderId || chatFoldersLoaded || !!chatFoldersError
  // A folder that pins a default crew starts its new chats there (the sidebar's
  // folder `+` does the same). An offline crew is reported, never replaced by a
  // silent Local chat.
  const routeFolderCrew = useFolderCrewRouter()
  // An embedded page never shows the global crew window (activeSlotState), so
  // the host's own opener shows the new crew chat there, as the sidebar does.
  const startCrewChat = useStartCrewChat(openPeerSession)
  const mobileNewSessionHere = async (opts?: { local?: boolean }) => {
    if (!mobileNewSessionReady || mobileNewSessionInFlightRef.current) return
    // One notice for both failures below. The body stays the raw error text,
    // which is the key the error journal matches for the notice's ask-agent
    // hand-off; the title names what failed.
    const fail = (error: unknown, title = i18nT('pages.chatPage.could_not_start_a_new_session')) =>
      showActionError(errMessage(error) || i18nT('pages.chatPage.unknown_error'), title)
    if (mobileNewFolderId && !chatFoldersLoaded) return fail(chatFoldersError)
    const folderId = mobileNewFolder ? mobileNewFolderId : ''
    const crewRoute = opts?.local ? ({ kind: 'local' } as const) : routeFolderCrew(mobileNewFolder)
    if (crewRoute.kind === 'offline') {
      // A state, not a failure. Its remedy sits inside the notice, as in the
      // sidebar: this one chat on Local. The menu's Local item stays too, for a
      // person who opens the menu again; the folder keeps its crew.
      return showActionError(crewRoute.registered
        ? i18nT('pages.chatSidebar.folder_crew_offline', { name: crewRoute.name })
        : i18nT('pages.chatSidebar.folder_crew_not_registered', { name: crewRoute.name }), undefined, undefined, true, {
        label: i18nT('pages.chatSidebar.folder_crew_new_on_local', { name: mobileNewFolder?.name ?? '' }),
        onClick: () => { void mobileNewSessionHere({ local: true }) },
      })
    }
    if (crewRoute.kind === 'crew') {
      mobileNewSessionInFlightRef.current = true
      setMobileNewSessionBusy(true)
      try {
        await startCrewChat(crewRoute.id)
        // The crew window opens without switching slots, so the slot-switch
        // clear never runs: drop an earlier "crew is offline" notice (and its
        // Local button) here. A failure notice stays.
        setActionError(prev => (prev?.status ? null : prev))
      } catch (error) {
        return fail(error)
      } finally {
        mobileNewSessionInFlightRef.current = false
        setMobileNewSessionBusy(false)
      }
      return
    }
    // Only a folder's own pin names an agent; otherwise the server stamps the
    // default custom agent (a template), never the default crewmate alias.
    const agent = folderId ? resolveFolderAgent(chatFolders, folderId, '') : undefined
    const project = folderId ? resolveFolderProjectDir(chatFolders, folderId) : undefined
    const prefill = mobileNewFolder?.default_prompt
    mobileNewSessionInFlightRef.current = true
    setMobileNewSessionBusy(true)
    try {
      const slot = await dispatch(createSlot({
        agent,
        mode: mode || '',
        ...(folderId ? { folder_id: folderId } : {}),
        ...(project ? { project } : {}),
        ...(prefill ? { prefill } : {}),
        crewModeDefault: true,
        previousProject: true,
      })).unwrap()
      // The current session can sit in a collapsed folder when it was opened
      // from search or a link, and createSlot opens the folder path only for a
      // default-folder create. Open it here, or the drawer shows no row for the
      // new chat. Only while it is active: a user who moved away keeps the
      // sidebar they had.
      dispatch(requestSlotFolderOpen({ key: slot.key, folder_id: slot.folder_id, onlyIfActive: true }))
    } catch (error) {
      // Same stale-project-dir sentence as the drawer's folder `+`, as the
      // notice title: it is the one create failure the user can fix, so name
      // the missing path.
      return fail(error, folderId && isStaleProjectDirError(error)
        ? i18nT('pages.chatSidebar.folder_project_dir_missing', { path: project ?? '' })
        : undefined)
    } finally {
      mobileNewSessionInFlightRef.current = false
      setMobileNewSessionBusy(false)
    }
    // Touch devices skip focus by design (no keyboard pop); this only matters
    // for a narrow desktop window, where the caret should follow the create.
    focusComposer()
  }
  const mobileNewSessionLabel = mobileNewFolder
    ? i18nT('pages.chatSidebar.new_chat_in_name', { name: mobileNewFolder.name })
    : i18nT('pages.chat.sessionFlyout.new_chat')
  // The item leads the session (chevron) menu on the phone. It is not a third
  // control beside the sessions toggle: the bar's centre cell holds two
  // (AUTOSDE `max-two-buttons-per-row`, narrow-viewport.md).
  // While the folder's crew is offline the menu also offers this one chat on
  // Local, as the sidebar's offline notice does; the folder keeps its crew.
  // Subscribed so the menu follows a crew that drops or comes back while the
  // session is open; the router itself reads the store without subscribing.
  const warmCrews = useAppSelector(s => s.instances?.warm)
  const mobileCrewOffline = useMemo(
    () => routeFolderCrew(mobileNewFolder).kind === 'offline',
    // eslint-disable-next-line react-hooks/exhaustive-deps -- warmCrews is the re-run trigger the router cannot declare
    [routeFolderCrew, mobileNewFolder, warmCrews],
  )
  const mobileNewSessionItem = {
    label: mobileNewSessionLabel,
    disabled: !mobileNewSessionReady || mobileNewSessionBusy,
    onSelect: () => { void mobileNewSessionHere() },
    ...(mobileCrewOffline ? {
      localInstead: {
        // "New chat in <folder> on Local", not "Start this chat…": this menu
        // belongs to an open session, and the item must not read as moving it.
        label: i18nT('pages.chatSidebar.folder_crew_new_on_local', { name: mobileNewFolder?.name ?? '' }),
        onSelect: () => { void mobileNewSessionHere({ local: true }) },
      },
    } : {}),
  }

  // A memory-mode switch in flight. The composer is disabled meanwhile so the
  // draft and uploads it carries cannot change under it; the ref is the
  // synchronous read for upload paths and a second click on the chip.
  const [memorySwitching, setMemorySwitching] = useState(false)
  const memorySwitchingRef = memorySwitch.lockRef
  // An optimize in flight on the session on screen. A switch started now
  // would carry the pre-optimize text and deliver the rewrite to the session
  // it deletes, so the chip waits for the optimize to settle.
  const [composerOptimizing, setComposerOptimizing] = useState(false)
  const composerOptimizingRef = useRef(false)
  const handleOptimizingChange = useCallback((optimizing: boolean) => {
    composerOptimizingRef.current = optimizing
    setComposerOptimizing(optimizing)
  }, [])

  // Unchanged from the inline WelcomeView handler; shared with the composer memory chip.
  const switchMemoryMode = async (newMode: MemoryMode) => {
    if (!activeSlot || memorySwitchingRef.current || composerOptimizingRef.current) return
    const { lockRef: _lockRef, ...composer } = memorySwitch
    const { composerMountedRef } = composer
    // The composer is locked for the whole switch (see `memorySwitching`):
    // nothing can be typed, pasted or attached in either session until it
    // settles, so the draft and uploads are moved exactly once below.
    memorySwitchingRef.current = true
    setMemorySwitching(true)
    const unlock = () => {
      memorySwitchingRef.current = false
      if (composerMountedRef.current) setMemorySwitching(false)
    }
    // Bounded: a create or switch that never settles must not leave every
    // composer locked. On timeout the lock lifts and the switch, whenever it
    // settles, keeps both sessions and carries nothing.
    const attempt = { timedOut: false }
    const timer = setTimeout(() => {
      attempt.timedOut = true
      unlock()
      showActionError(i18nT('components.welcomeView.memory_switch_timed_out'))
    }, memorySwitchTimeoutMs())
    let handedOver = false
    try {
      const { runMemorySwitch } = await import('../memoryModeSwitch')
      handedOver = await runMemorySwitch({
        ...composer, dispatch, slot: currentSlot, mode,
        showActionError: message => showActionError(message),
      }, activeSlot, newMode, attempt)
    } catch (error) {
      // The module failed to load (an offline reload of a stale tab).
      if (!attempt.timedOut) showActionError(errMessage(error) || i18nT('pages.chatPage.unknown_error'))
    } finally {
      clearTimeout(timer)
      // A timed-out attempt already unlocked; a newer switch may hold the lock now.
      if (!attempt.timedOut) unlock()
    }
    // Deleted after the unlock: the user is already in the replacement.
    if (handedOver) {
      try { await dispatch(deleteSlot(activeSlot)).unwrap() } catch (error) {
        // A rejected delete leaves the moved uploads with the replacement,
        // where the user is, and the old slot keeps its own later work.
        // The old slot is still alive, so it is no longer replaced.
        forgetSlotSuccession(activeSlot)
        showActionError(errMessage(error) || i18nT('pages.chatPage.unknown_error'))
      }
    }
  }
  // A Split View pane's memory-mode switch moves this page's own draft of the
  // replaced session too: the page keeps it apart from the pane's.
  const carryHostDraft = (from: string, next: string) => { carryComposerDraft(memorySwitch, from, next) }
  // The welcome screen puts its memory chip directly above the composer.
  const showComposerMemoryChip = isWelcomeState
  return {
    flyoutNew, panelMaximized, panelFillWidth, mobileSessionsToggle, topbarSessionsToggle, mobileNewSessionItem, switchMemoryMode, showComposerMemoryChip,
    memorySwitching, composerOptimizing, handleOptimizingChange, carryHostDraft,
  }
}
