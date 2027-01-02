/**
 * The chat SidePanel docked to the Crewmates page. `useMembersPageSidePanel`
 * binds it to the open crewmate's confirmed slot: the tab strip, the views it
 * withholds, the document and terminal actions, reply threads, the dashboard
 * preview and session links and mount continuity. `MembersPageSidePanel` renders it as a
 * docked column or an overlay, with an open reply thread over its tabs.
 *
 * The hook also declares two pieces of Profile-card state, at their place in
 * the page's hook order: the Sessions tab's driving list (its committed order
 * and fold) and the Schedules draft's retention flags.
 *
 * The `MembersPage` facade calls each hook here at the point its code sits in
 * the page's hook order, which `MembersPage.owners.test.tsx` pins: React runs
 * a component's effects in registration order, so moving one is a behaviour
 * change even when every test of the moved code still passes.
 */
import { useCallback, useEffect, useMemo, useRef, useState, type Dispatch, type SetStateAction } from 'react'
import { type NavigateFunction, type Location, type SetURLSearchParams } from 'react-router-dom'
import { LayoutDashboard, Route, Search } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { type MemberRosterRow } from '../../api/client'
import { crewDisplayName } from '../../components/AgentSelector'
import { useQuery, type QueryClient } from '@tanstack/react-query'
import type { ThreadHooks } from '../../app-sdk/messageRenderers'
import { threadsApi, threadsQueryKey } from '../../api/threads'
import ThreadPanel from './ThreadPanel'
import { useCrewmateThreadsFlag } from '../../hooks/useCrewmateThreadsFlag'
import CrewDashboardTab from './CrewDashboardTab'
import { useDashboardPanelLinkOpener } from './dashboardPanelLinks'
import BotSessionsPanelTab from './BotSessionsPanelTab'
import type { MateSessionOpenHint } from './MateSessionsTranscriptHits'
import BotSessionListSwitches from './BotSessionListSwitches'
import { useRunningBotTasks } from './BotTaskRows'
import { memberCapabilitiesLink, type CapabilityFix } from '../chat/errorCardKinds'
import { isDashboardPreview, withoutDashboardPreview } from './dashboardPreview'
import { claimDashboardOnLoad } from './dashboardOnLoad'
import { sendCardReply } from './sendCardReply'
import { sessionTitleRoster } from '../../utils/sessionRoster'
import { sessionDisplayTitle } from '../../utils/sessionDisplayTitle'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
import { AnimatePresence, motion } from 'framer-motion'
import { isSidePanelHidden, shouldMountSidePanel, sidePanelDockMotion } from '../chat/sidePanelMount'
import { BOTS_SIDE_PANEL_WIDTH_KEY } from '../chat/sidePanelWidth'
import type { SidePanelLeadingTab, SidePanelWithholdable } from '../chat/SidePanel'
import SidePanel, { SIDE_PANEL_MIN_W } from '../chat/LazySidePanel'
import { useRailWidth } from '../../hooks/useRailWidth'
import { useRenderedLocationIsCurrent } from '../../hooks/useRenderedLocationIsCurrent'
import { useAnyLiveAppTab, usePanelTabs, type ViewKind } from '../../hooks/usePanelTabs'
import { uiLocation } from '../../uiLocations/uiLocation'
import { usePanelTabDescriptors } from '../../hooks/panelTabRegistry'
import { usePanelDocumentActions } from '../../hooks/usePanelDocumentActions'
import { useMemberDocumentComments } from '../../hooks/useMemberDocumentComments'
import { useRunInTerminalBridge, useRunInTerminalRefs } from '../../hooks/useRunInTerminalBridge'
import { browserStageStore, registerBrowserStageHost } from '../../hooks/useBrowserLive.stage'
import { useSlotRunsHere } from '../../components/sessionEnvironmentHooks'
import { lastActivityEpoch } from '../chat/sessionOrder'
import { type ChatSlot } from '../../types'
import { type MembersPageProfileFlight, type MembersPageProfileState } from './MembersPageProfile'
import { type MembersPageRosterView } from './MembersPageRoster'
import { type MembersPageThreadState } from './MembersPageThread'
import { CREW_HISTORY_SEARCH_TAB_ID, CREW_HISTORY_SEARCH_TAB_IDS, useCrewHistorySearchTab } from './useCrewHistorySearchTab'
import { historySearchHostMarks } from '../../hooks/useMessageSearch'
import { CREW_DASHBOARD_TAB_ID, CREW_PANEL_TAB_IDS, CREW_SESSIONS_TAB_ID, MEMBER_PARAM, MEMBERS_UNCONFIRMED_WITHHELD_VIEWS, MEMBERS_WITHHELD_VIEWS, PANEL_GAPS_W, type ProfileCardOpen } from './membersPageModel'
import { type MembersPageDrawers } from './useMembersPageDrawers'
import { type MembersPageLayout } from './useMembersPageLayout'
import { type MembersPageNavigation } from './useMembersPageNavigation'
import { isWakeKey, isWakeOf } from '../../lib/crewWorkers'
import { useStore } from 'react-redux'
import { lookupClosedSession, noLaterPick, openClosedSession } from '../../lib/openClosedSession'
import type { ClosedSessionActions } from '../../components/markdown/contexts'
import { hearConfirms } from '../../components/ConfirmDialog'
import { useAppDispatch, type RootState } from '../../store'
import { stageDashboardDraft } from './crewDashboardStage'
import { useChatPins } from '../../hooks/useChatPins'
import { composerRowFor, requestMessageJump } from '../../lib/pendingMessageJump'
import { selectSlotMessages } from '../../store/chatSlice'

/** The chat side panel's right-dock mount preset — module-pure, so one
 *  constant serves every render. */
const dockMotion = sidePanelDockMotion('right')

/** `/members?member=<Bot>&session=<key>`: open that session in the Sessions tab. */
const SESSION_LINK_PARAM = 'session'

interface MembersPageSidePanelStateOptions {
  layout: MembersPageLayout
  profileCard: MembersPageProfileState
  drawers: MembersPageDrawers
  rosterView: MembersPageRosterView
  thread: MembersPageThreadState
  navigate: NavigateFunction
  location: Location
  queryClient: QueryClient
  activeName: string
  searchParams: URLSearchParams
  setSearchParams: SetURLSearchParams
  profile: ProfileCardOpen | null
  setProfile: Dispatch<SetStateAction<ProfileCardOpen | null>>
  liveSlots: ChatSlot[]
  slotsLoaded: boolean
  active: MemberRosterRow | undefined
  activeMemberName: string
}

/** The side panel's binding to the confirmed slot, and the Profile tab state declared beside it. */
export function useMembersPageSidePanel({
  layout, profileCard, drawers, rosterView, thread, navigate, location, queryClient, activeName, searchParams,
  setSearchParams, profile, setProfile, liveSlots, slotsLoaded, active, activeMemberName,
}: MembersPageSidePanelStateOptions) {
  const { winW, beside, setOverlayOpen, setDockedOpen, panelVisible, isMobile } = layout
  const { openProfile, schedGuardRef, schedAtStakeRef } = profileCard
  const { sidePanelPhase, panelSlides } = drawers
  const { crewmateLabel } = rosterView
  const { activeSlot, confirmedSlot, connected } = thread
  // Crewmate-panel IA: the right column rests at 60% of the content row (the
  // window minus the live nav rail), clamped so the thread keeps its minimum.
  // The same number sizes the docked profile card, so card and panel swap in
  // place; a width the user dragged (persisted by SidePanel) wins over it.
  const railW = useRailWidth()
  const panelDefaultW = Math.max(SIDE_PANEL_MIN_W, Math.round((winW - railW) * 0.6))
  // The profile card: a hover card a third of the row wide (clamped to its
  // column by the style in `MembersPageProfileCard`, MembersPageProfile.tsx), never the side
  // panel's width.
  const profileCardW = Math.max(360, Math.round((winW - railW) * 0.34))
  // Sessions this member is driving: every live slot whose `created_by` is the
  // member's DM slot key. A member dispatches its real work into worker
  // sessions it opens via session_create and steers via session_send, and the
  // backend fences a member caller to the slots it created — so "created by"
  // IS "driven by", and the durable birth attribution is the whole source of
  // truth (no transcript scraping for the `[sent by session …]` prefix). Rides
  // the already-subscribed WS `slots` frames, which is also what gives each row
  // its live status — the same running / needs-approval / needs-input signals
  // the sidebar dot reads. Newest activity first; a closed worker leaves the
  // live slots and therefore this list, which is the honest reading of
  // "driving right now".
  const activeMemberKey = activeSlot || active?.slot_key || ''
  // The ORDER is committed per DRIVEN SET, not per frame. `liveSlots` refreshes
  // on every WS slots frame and `lastActivityEpoch` advances whenever a worker
  // does anything, so sorting per render moves rows under the cursor mid-click —
  // and each row is a jump into a session, so a shifted row navigates into the
  // WRONG one.
  // Row CONTENT still updates from every frame (status dot, title, timestamp);
  // only the positions hold, until the driven set changes (a worker opens or
  // closes) or the member does, either of which re-sorts from scratch by
  // recency. Same rule as the roster order (`orderedMembers`, in
  // MembersPageRoster.tsx), and the same reason.
  const committedDrivingRef = useRef<{ member: string; keys: string[] }>({ member: '', keys: [] })
  // The side panel's tab strip, bucketed by the member's slot key exactly as
  // the chat page buckets by chat slot: switching members swaps the whole strip
  // and switching back restores it. Keyed on the POST-CONFIRMED `activeSlot`
  // ONLY — never the roster's derived key. That key is a stale binding until
  // the thread endpoint confirms it (see the `slots` comment in MembersPage.tsx): an
  // ordinary slot can occupy the canonical key after a restart, the POST then
  // answers 409 and `activeSlot` stays empty, and a panel bound to the derived
  // key would aim Side chat / Terminal / Summary at that unrelated session.
  // While no confirmed slot exists the strip lives in the shared no-slot bucket
  // and every slot-bound view is withheld (`hiddenViews` below); the Crew
  // summary needs no slot and stays.
  const panelTabDescriptors = usePanelTabDescriptors()
  const tabsCtl = usePanelTabs(activeSlot || null, panelTabDescriptors, { leadingIds: CREW_PANEL_TAB_IDS, keepFocusIds: CREW_HISTORY_SEARCH_TAB_IDS })
  // The member slot's project directory (the WS slots frame carries it) roots
  // the Files tab and is the cwd a Terminal tab spawns in. Only a record from
  // the CURRENT snapshot counts: a reconnect drops `slotsLoaded` but keeps the
  // pre-disconnect `slots` until the fresh frame lands, and the thread POST
  // can confirm inside that window — binding to the stale record would root
  // Files / Terminal in whatever project the key had BEFORE the restart, and a
  // save or command dispatched then would land in the wrong workspace. The
  // record must also be the member's own (`mode === 'member'`): a 200 confirm
  // names the member slot, never an ordinary session that happens to hold
  // the canonical key (that case answers 409 and never confirms).
  const activeLiveSlot = useMemo(
    () => (confirmedSlot && slotsLoaded
      ? liveSlots.find((s) => s.key === confirmedSlot && s.mode === 'member')
      : undefined),
    [liveSlots, slotsLoaded, confirmedSlot],
  )
  // The DM slot's RESOLVED project directory. Not `active.workspace`: that is
  // the workspace NAME the crew record carries (a key into the configured
  // workspaces, "default" for most), and the backend resolves it to a directory
  // when it opens the member slot (`default_project_dir`), which is what the
  // slot frame's `project` holds. Handing the name to Files / Terminal rooted
  // both in a folder literally called "default".
  const projectDir = activeLiveSlot?.project || undefined
  // Terminal needs the slot RECORD, not just the confirmed key: the thread
  // POST answers before the WS `slots` frame that carries the slot's project,
  // and a shell spawned in that window would take `cwd: undefined` — the
  // backend's HOME fallback — with no re-rooting once the frame lands. Gate on
  // the record being present, not on `project` being set: a member with no
  // project legitimately opens its shell in the fallback cwd, exactly as a
  // project-less chat does.
  const slotRecordPresent = !!activeLiveSlot
  // Views this host withdraws from the strip and the + menu. Always: the views
  // fed by ChatPage-owned transcript indexes (pull-request / issue / link
  // extraction, the pins query) — this page has none of those, and an empty
  // Changes chip on the monitoring page would assert "nothing changed" while a
  // member is editing. `summary` is withheld too: Profile Sessions and the generated
  // Dashboard already own the member-level views. So is the pinned Artifacts tab:
  // this page's standing tabs are Dashboard, Sessions + Files only, while every + menu view
  // stays offered (see MEMBERS_WITHHELD_VIEWS). Until the thread is confirmed, EVERY slot-bound view is
  // withheld as well, per the binding rule above — and so is Terminal: while
  // unconfirmed the strip sits in the shared no-slot bucket, so a PTY opened
  // then would be orphaned (live shell, unreachable tab) the moment the
  // confirmation re-keys the strip to the member's slot; app-contributed tabs
  // (`'app'`) likewise, since the re-key would remount their `AppHost` and
  // discard the app's own unsaved state. Terminal stays withheld a moment
  // longer — until the WS slots frame carries the confirmed slot, so its cwd
  // is known (see slotRecordPresent).
  const hiddenViews = useMemo<ReadonlySet<SidePanelWithholdable>>(
    () =>
      new Set<SidePanelWithholdable>(
        !confirmedSlot
          ? MEMBERS_UNCONFIRMED_WITHHELD_VIEWS
          : !slotRecordPresent
            ? [...MEMBERS_WITHHELD_VIEWS, 'terminal']
            : MEMBERS_WITHHELD_VIEWS,
      ),
    [confirmedSlot, slotRecordPresent],
  )
  // The selection toolbar's "Ask about this" on the thread: the Side Chat for
  // this member lives in the panel's Side tab (the chat page's home for it),
  // so opening it means focusing that tab — and revealing the panel if it is
  // hidden, in either placement, since a tab behind a hidden panel is not "on
  // screen". Only the endpoint-confirmed slot may host it (the pane is keyed on
  // that same slot, so the two agree); `false` tells the selection seam the Ask
  // did NOT happen, so it never seeds a quote into a Side Chat that never
  // opened. Switching the side-panel tab leaves the Profile card mounted, so a
  // schedule draft there is not an exit and needs no discard guard.
  const openMemberSideChat = useCallback((slot: string): boolean => {
    if (!confirmedSlot || slot !== confirmedSlot) return false
    tabsCtl.openView('side')
    if (beside) setDockedOpen(true)
    else setOverlayOpen(true)
    return true
  }, [confirmedSlot, tabsCtl, beside, setDockedOpen, setOverlayOpen])
  // Legacy-named ChatPane seam: the quiet-chat link opens Profile on Sessions,
  // where the sessions this crewmate is driving now live. Changing the card tab
  // remounts its pushed page, so a schedule draft takes the same guard as every
  // other Profile exit.
  const openCrewWorkLog = useCallback(() => {
    const open = () => openProfile('sessions')
    if (!schedAtStakeRef.current()) { open(); return }
    void schedGuardRef.current().then((ok) => { if (ok) open() })
  }, [openProfile, schedAtStakeRef, schedGuardRef])
  // The card's Workspace tile opens the panel's Files view. A docked Profile
  // column occupies the space the revealed panel needs, so this accepted exit
  // closes that card exactly like togglePanel's reveal path. A floating Profile
  // stays mounted beside the panel — and so is never asked: the draft question
  // belongs only to an exit that unmounts the card, and a "keep my draft" here
  // would otherwise block Files for a draft that was never at risk. Resolves
  // whether the view opened: false when the person kept the draft.
  const openCrewView = useCallback((view: ViewKind): Promise<boolean> => {
    const unmountsCard = profile?.placement === 'column'
    const focus = () => {
      if (unmountsCard) setProfile(null)
      tabsCtl.openView(view)
      if (beside) setDockedOpen(true)
      else setOverlayOpen(true)
    }
    if (!unmountsCard || !schedAtStakeRef.current()) { focus(); return Promise.resolve(true) }
    return schedGuardRef.current().then((ok) => { if (ok) focus(); return ok })
  }, [tabsCtl, beside, setDockedOpen, profile, schedAtStakeRef, schedGuardRef, setOverlayOpen, setProfile])
  // The session open in the panel's Sessions tab, per Bot (keyed on the Bot's
  // thread key), so it survives a tab switch and a Bot switch and back. Only the
  // Sessions tab reads it; the Dashboard tab never does.
  const [openSessionBy, setOpenSessionBy] = useState<Record<string, { key: string; hint?: MateSessionOpenHint }>>({})
  // The open session's pane holds focus: it then owns the page's one dictation
  // key, which the Bot thread's composer gives up (MembersPageThread).
  const [panelSessionFocused, setPanelSessionFocused] = useState(false)
  const openPanelSessionPick = activeMemberKey ? openSessionBy[activeMemberKey] : undefined
  const openPanelSession = openPanelSessionPick?.key ?? null
  const openPanelSessionHint = openPanelSessionPick?.hint
  // The latest session pick on this page, which supersedes a closed-session click
  // that has not resumed yet (`closedSessionActions`): another such click, a
  // session opened in the panel, another Bot, or leaving the page.
  const closedClickRef = useRef(0)
  useEffect(() => () => { closedClickRef.current += 1 }, [activeMemberKey])
  const setOpenPanelSession = useCallback((key: string | null, hint?: MateSessionOpenHint) => {
    if (!activeMemberKey) return
    if (key) closedClickRef.current += 1
    setOpenSessionBy((prev) => {
      const next = { ...prev }
      if (key) next[activeMemberKey] = { key, ...(hint ? { hint } : {}) }
      else delete next[activeMemberKey]
      return next
    })
  }, [activeMemberKey])
  // Profile > Sessions: a row click opens that session in the panel's Sessions
  // tab, revealing the panel. A docked Profile column holds the space the panel
  // needs, so it closes behind the same draft question as `openCrewView`.
  const openSessionInPanel = useCallback((key: string, hint?: MateSessionOpenHint) => {
    const unmountsCard = profile?.placement === 'column'
    const focus = () => {
      if (unmountsCard) setProfile(null)
      // An open reply thread is drawn over the whole panel; it steps aside.
      setOpenThreadMid(null)
      setOpenPanelSession(key, hint)
      tabsCtl.setActive(CREW_SESSIONS_TAB_ID)
      if (beside) setDockedOpen(true)
      else setOverlayOpen(true)
    }
    if (!unmountsCard || !schedAtStakeRef.current()) { focus(); return }
    void schedGuardRef.current().then((ok) => { if (ok) focus() })
  }, [profile, setProfile, setOpenPanelSession, tabsCtl, beside, setDockedOpen, setOverlayOpen, schedAtStakeRef, schedGuardRef])
  // Session routing inside the DM transcript. A crewmate's prose names sessions
  // constantly -- "picked this up in `chat-2235-…`", a `/chat?sid=…` link to the
  // worker it dispatched -- and until now every one of those was inert here
  // while the same text on the chat page resolved.
  //
  // The roster is the WS `slots` frame this page already subscribes to, narrowed
  // by the shared builder to the slots the DESTINATION can render: the handler
  // navigates to the unified chat view, so a chip to anything that view drops
  // would clear itself on arrival. Withheld -- not emptied -- until a real
  // snapshot has arrived and the socket is up: absent means "this surface does
  // not know which sessions exist", which is the honest answer then, and it
  // leaves the link plain rather than live-looking and dead.
  // Rebuilt on a language switch too: the roster's "Untitled session" label is localized (#23059).
  const languageGeneration = useLanguageGeneration()
  // eslint-disable-next-line react-hooks/exhaustive-deps -- languageGeneration is the trigger, not an input
  const sessionRoster = useMemo(() => sessionTitleRoster(liveSlots), [liveSlots, languageGeneration])
  // A foreign slot is NOT hosted in this page's own pane -- it belongs to the
  // chat page, with its sidebar, its history paging and its composer. Same
  // primitive the Driving-sessions rows use.
  const openSessionOnChatPage = useCallback(
    (key: string) => { navigate(`/chat?sid=${encodeURIComponent(key)}`) },
    [navigate],
  )
  // Reply threads (screen 07). The footer data per message is one small read
  // beside the transcript; the open thread takes over the side panel while it
  // is on screen, and closing it hands the panel's tabs back. Keyed on the
  // CONFIRMED slot only, like every other slot-bound view here.
  // Behind `dashboard.crewmate_threads` (off by default): off, no footer read
  // is made, no Reply in thread control is offered and no panel is mounted --
  // the routes answer 404 then, so a control drawn anyway would only reach a
  // refusal. Flipping the flag off closes an open thread. A config read that
  // FAILED is not "off": the flag keeps its last known value and the failure
  // is said in MembersPageThread.tsx (ErrorNotice + Retry), so threads that are on do not vanish
  // as if the switch had been flipped.
  const {
    on: threadsOn,
    failed: threadsFlagFailed,
    retrying: threadsFlagRetrying,
    retry: retryThreadsFlag,
  } = useCrewmateThreadsFlag()
  const [openThreadMid, setOpenThreadMid] = useState<string | null>(null)
  useEffect(() => { setOpenThreadMid(null) }, [confirmedSlot, threadsOn])
  const threadsQuery = useQuery({
    queryKey: threadsQueryKey(confirmedSlot || ''),
    queryFn: ({ signal }) => threadsApi.summary(confirmedSlot, signal),
    enabled: threadsOn && !!confirmedSlot,
    staleTime: 30_000,
  })
  const threadSummaries = threadsQuery.data?.threads
  const openReplyThread = useCallback((mid: string) => {
    setOpenThreadMid(mid)
    if (beside) setDockedOpen(true)
    else setOverlayOpen(true)
  }, [beside, setDockedOpen, setOverlayOpen])
  const closeReplyThread = useCallback(() => setOpenThreadMid(null), [])
  const threadHooks = useMemo<ThreadHooks | undefined>(
    () => (threadsOn && confirmedSlot
      ? {
          summaryOf: (mid: string) => threadSummaries?.[mid],
          onOpen: openReplyThread,
          crewmateName: activeName,
        }
      : undefined),
    [threadsOn, confirmedSlot, threadSummaries, openReplyThread, activeName],
  )
  // Whether each leading tab's body is on screen — the gate for its data reads.
  // Read from what the panel SHOWS (`onActiveTabChange`), not from the stored
  // focus: a stored focus on a withheld view falls back to the first leading tab
  // in the strip without moving the store, and that tab must load when it is the
  // one on screen.
  const [shownTabId, setShownTabId] = useState<string | null>(null)
  const activeTabId = shownTabId ?? tabsCtl.activeId
  const dashboardVisible = panelVisible && activeTabId === CREW_DASHBOARD_TAB_ID
  const historySearch = useCrewHistorySearchTab({
    activeTabId, setActive: tabsCtl.setActive, fallbackTabId: CREW_DASHBOARD_TAB_ID, isMobile, beside, setDockedOpen, setOverlayOpen, closeReplyThread,
    panelOpen: panelVisible,
    panelShown: panelVisible && !(threadsOn && openThreadMid),
  })
  const [dashboardVisitedFor, setDashboardVisitedFor] = useState<string | null>(null)
  useEffect(() => {
    // Once the Dashboard has been on screen for this crewmate its body stays
    // mounted across tab switches in the strip (Dashboard <-> Files), so the
    // report keeps its scroll and its minted document instead of re-minting.
    if (dashboardVisible) setDashboardVisitedFor(activeMemberKey)
  }, [dashboardVisible, activeMemberKey])
  const closeOverlay = useCallback(() => setOverlayOpen(false), [setOverlayOpen])
  // Mount continuity — the chat page's rule, verbatim: a live Browser tab (its
  // WebContentsView) or a body-owning app tab (any slot's) cannot survive a
  // remount, so while one exists a closed overlay is kept mounted and hidden
  // rather than unmounted.
  const hasLiveAppTab = useAnyLiveAppTab()
  const hasBrowserTab = tabsCtl.tabs.some((tab) => tab.kind === 'browser')
  const hasTaskDashboard = tabsCtl.tabs.some(tab => tab.kind === 'command-center')
  const mountInput = { activityOpen: panelVisible, hasLiveAppTab, hasBrowserTab, hasTaskDashboard }
  const panelMounted = shouldMountSidePanel(mountInput)
  const panelHidden = isSidePanelHidden(mountInput)
  // Phone, and a desktop trackpad drag: the slide owns the panel's presence.
  // It stays mounted and shown while a drag is revealing it or a close is
  // still carrying it out, which the open flag alone cannot say.
  const sidePanelOnScreen = panelSlides ? panelMounted || sidePanelPhase !== 'closed' : panelMounted
  const sidePanelHiddenNow = panelSlides ? panelHidden && sidePanelPhase === 'closed' : panelHidden
  // File / artifact / save for the panel's Files, Artifacts and document tabs —
  // the chat page's own implementation, not a copy. A failed read is reported
  // above the thread; an open reveals whichever placement is live, since the
  // tab it focused is otherwise behind a hidden panel. Each placement arms its
  // OWN flag: arming `overlayOpen` from the docked column would leave the
  // overlay already open over the thread the next time the window narrows.
  const activeSlotRef = useRef<string | null>(confirmedSlot || null)
  activeSlotRef.current = confirmedSlot || null
  const besideRef = useRef(beside)
  besideRef.current = beside
  const [actionError, setActionError] = useState('')
  // A failed document read or comment send is reported above the thread. In
  // overlay mode the open panel covers exactly that spot — the click that
  // failed happened inside it — so the overlay closes as the notice appears;
  // otherwise the failure is silent to the person who caused it.
  const showActionError = useCallback((message: string) => {
    setActionError(message)
    if (!besideRef.current) setOverlayOpen(false)
  }, [setOverlayOpen])
  const showStopFailed = useCallback((message: string, slot: string) => {
    if (slot === activeSlotRef.current) showActionError(message)
  }, [showActionError])
  // Every caller just opened a tab for the person to look at, so an open reply
  // thread, drawn opaque over the whole panel, steps aside for it.
  const revealPanelAfterOpen = useCallback(() => {
    closeReplyThread()
    if (besideRef.current) setDockedOpen(true)
    else setOverlayOpen(true)
  }, [closeReplyThread, setDockedOpen, setOverlayOpen])
  // The Pins tab of the bot's chat, fed by the same pins query its messages
  // pin through. A pin's jump lands in the thread (`useCrewmateMessageJump`).
  const { pins, loading: pinsLoading, listFailed: pinsLoadFailed, unpinById, error: pinsError, clearError: clearPinsError } = useChatPins(confirmedSlot || undefined)
  // A failed unpin from the tab shows in the thread's pin notices (`hostPinError`).
  const hostPinError = useMemo(() => ({ error: pinsError, onDismiss: clearPinsError }), [pinsError, clearPinsError])
  const openMemberPins = useCallback(() => {
    if (!confirmedSlot) return
    tabsCtl.openView('pins')
    revealPanelAfterOpen()
  }, [confirmedSlot, tabsCtl, revealPanelAfterOpen])
  const jumpToPin = useCallback((messageTs: string, mid?: string) => {
    if (!confirmedSlot) return
    // As an overlay the panel covers the thread the jump lands in.
    if (!besideRef.current) setOverlayOpen(false)
    requestMessageJump({ slotKey: confirmedSlot, ts: messageTs, mid })
  }, [confirmedSlot, setOverlayOpen])
  // Put in composer on a pinned message the person wrote: the thread lands on
  // it and its full text (pastes expanded) joins the thread's draft, never
  // sent, once its row is loaded (`useCrewmateMessageJump`). True only when
  // the row is loaded now, so the button claims nothing a page-in may fail.
  const pinStore = useStore<RootState>()
  const putPinInComposer = useCallback((messageTs: string, mid?: string): boolean => {
    if (!confirmedSlot) return false
    if (!besideRef.current) setOverlayOpen(false)
    requestMessageJump({ slotKey: confirmedSlot, ts: messageTs, mid, fill: true })
    return !!composerRowFor(selectSlotMessages(pinStore.getState(), confirmedSlot), messageTs, mid)
  }, [confirmedSlot, pinStore, setOverlayOpen])
  const unpin = useCallback((id: string) => { void unpinById(id).catch(() => {}) }, [unpinById])
  // A Sessions row's Live shows that worker's browser big in this panel's
  // Preview tab, as on the chat page. Expand or Replay on the Bot's own browser
  // card in its thread keeps the full-screen sheet that card hosts: the host
  // hands the thread's key back to the store as a sheet. The page is the host
  // only while its thread is confirmed: the Preview tab is withheld otherwise,
  // and with no host the store opens the sheet, as on a page with no side panel
  // (the unregister also drops a panel stage, so no card keeps pointing at it).
  // The callback goes through a ref, so a render does not re-register it. When
  // the person keeps a docked Profile's schedule draft, the worker's stage is
  // dropped and an open reply thread stays where it is.
  const threadKeyRef = useRef(confirmedSlot)
  threadKeyRef.current = confirmedSlot
  const openPreviewRef = useRef<(key: string) => void>(() => {})
  openPreviewRef.current = (key: string) => {
    if (key === threadKeyRef.current) {
      const stage = browserStageStore.get(key)
      if (stage?.surface === 'panel') browserStageStore.open(key, { turnId: stage.turnId, mode: stage.mode, preferSheet: true })
      return
    }
    void openCrewView('browser').then((opened) => {
      if (opened) { closeReplyThread(); return }
      if (browserStageStore.get(key)?.surface === 'panel') browserStageStore.close(key)
    })
  }
  useEffect(() => {
    if (!confirmedSlot) return undefined
    return registerBrowserStageHost((key) => openPreviewRef.current(key))
  }, [confirmedSlot])
  // A Sessions row's Live: that session's browser, live, in the Preview tab.
  const watchSessionBrowser = useCallback((key: string) => {
    browserStageStore.open(key, { turnId: null, mode: 'live' })
  }, [])
  const { openFile, openWorkingTreeDiff, openArtifact, saveFile } = usePanelDocumentActions({
    tabsCtl,
    slotRef: activeSlotRef,
    queryClient,
    showActionError,
    onOpened: revealPanelAfterOpen,
  })
  // Inline comments on a document in the side panel: the hook owns the send and
  // the "N comments sent" line; this owner supplies the confirmed DM slot, the
  // panel placement and the failure notice.
  const clearActionError = useCallback(() => setActionError(''), [])
  const { info: actionInfo, submitComments } = useMemberDocumentComments({
    connected, slotRef: activeSlotRef, besideRef, crewmateLabel, showActionError, clearActionError,
  })
  // "Run in terminal" from a crewmate chat's code blocks. Without a host here
  // the request had no receiver and the button timed out. The shell starts in
  // the member slot's project — the cwd this page's own Terminal tab spawns in
  // — and only once the slot record carrying it has arrived (slotRecordPresent).
  const runInTerminalCwdRef = useRef<string | undefined>(projectDir)
  runInTerminalCwdRef.current = projectDir
  const runInTerminalReadyRef = useRef(slotRecordPresent)
  runInTerminalReadyRef.current = slotRecordPresent
  const runInTerminalRefs = useRunInTerminalRefs()
  // The member chat's placement, as on the chat page: no dock shell here for a
  // chat that runs in a Session Environment workspace.
  const runsHere = useSlotRunsHere(confirmedSlot)
  const runsHereRef = useRef(runsHere)
  runsHereRef.current = runsHere
  const runInTerminalSlotRef = useRef(confirmedSlot)
  runInTerminalSlotRef.current = confirmedSlot
  const runInTerminalScope = useRunInTerminalBridge({
    queryClient,
    showActionError,
    cwdRef: runInTerminalCwdRef,
    readyRef: runInTerminalReadyRef,
    runsHereRef,
    slotRef: runInTerminalSlotRef,
    ...runInTerminalRefs,
  })
  // Transcript file links focus a side-panel tab, but the schedule draft now
  // lives in the separate Profile card. Opening a file leaves that card mounted,
  // so this compatibility wrapper deliberately does not invoke the draft guard.
  const openFileGuarded = useCallback((...args: Parameters<typeof openFile>) => {
    void openFile(...args)
  }, [openFile])
  // A folder a crewmate names in its reply opens as the panel's folder tab
  // against the DM slot, the way the chat page's folder chips do. Without it
  // the chip fell back to the OS file manager, which a remote or headless
  // gateway can only answer by copying the path.
  const { openFolder: openFolderTab } = tabsCtl
  const openFolderGuarded = useCallback((path: string) => {
    openFolderTab(path, activeSlotRef.current)
    revealPanelAfterOpen()
  }, [openFolderTab, revealPanelAfterOpen])
  // Same shape for an artifact a crewmate names in its reply: the panel's own
  // Artifacts opener (a document tab against the DM slot), fire-and-forget
  // like the file one. Without it the `/artifacts/<slug>` link opened the
  // standalone view in a new browser tab, out of the DM (#18320).
  const openArtifactGuarded = useCallback((slug: string) => {
    void openArtifact(slug)
  }, [openArtifact])
  // Opening one of the crewmate's sessions leaves `/members` for `/chat` outright, so it
  // destroys the Schedules form as surely as the identity pill does. It is a raw
  // `navigate`, which the leave channel never sees -- only callers that ask reach it --
  // so it asks here, like every other exit.
  const openSessionGuarded = useCallback((key: string) => {
    if (!schedAtStakeRef.current()) { openSessionOnChatPage(key); return }
    void schedGuardRef.current().then((ok) => { if (ok) openSessionOnChatPage(key) })
  }, [openSessionOnChatPage, schedAtStakeRef, schedGuardRef])
  // A link to a CLOSED session (#55751): looked up the way the chat page looks it
  // up, and its click resumes the session, then leaves for `/chat` (a bare `?sid=`
  // names no open session there). Once the check finds the session, it asks the
  // page's whole leave guard, so a kept draft or modal edit resumes nothing.
  const dispatch = useAppDispatch()
  const pickStore = useStore<RootState>()
  const closedSessionActions = useMemo<ClosedSessionActions>(() => ({
    lookup: lookupClosedSession,
    open: async (session) => {
      // Superseded before it resumes by a later pick here (`closedClickRef`) or
      // anywhere (`noLaterPick`), or by any other question asked meanwhile.
      const click = ++closedClickRef.current
      const noLater = noLaterPick(pickStore.getState)
      let asked = false
      const stopHearing = hearConfirms(() => { asked = true })
      try {
        const outcome = await openClosedSession(
          { ...session, leaveSplit: true }, dispatch, showActionError,
          () => click === closedClickRef.current && noLater() && !asked,
          () => { stopHearing(); return schedGuardRef.current() },
        )
        if (outcome === 'opened') navigate('/chat')
        return outcome
      } finally {
        stopHearing()
      }
    },
  }), [dispatch, navigate, pickStore, schedGuardRef, showActionError])
  const drivingSessions = useMemo(() => {
    if (!activeMemberKey) return []
    // Every session in the mate's tree, by the server's own `mate_root` stamp: an
    // adopted or released session keeps its birth `created_by` but has left it.
    // A turn an app woke the Bot in runs on a session of its own with no stamp,
    // so its key and Bot name supply its association (`isWakeOf`).
    const bot = liveSlots.find((s) => s.key === activeMemberKey && s.mode === 'member')?.agent || ''
    const mine = liveSlots.filter((s) => s.key !== activeMemberKey && (s.mate_root === activeMemberKey || isWakeOf(s, bot)))
    const byKey = new Map(mine.map((s) => [s.key, s]))
    const prev = committedDrivingRef.current
    const sameSet =
      prev.member === activeMemberKey &&
      prev.keys.length === byKey.size &&
      prev.keys.every((k) => byKey.has(k))
    const keys = sameSet
      ? prev.keys
      : [...mine].sort((a, b) => lastActivityEpoch(b) - lastActivityEpoch(a)).map((s) => s.key)
    committedDrivingRef.current = { member: activeMemberKey, keys }
    return keys.map((k) => byKey.get(k)).filter((s): s is (typeof mine)[number] => !!s)
  }, [liveSlots, activeMemberKey])
  // The Preview tab's agent browser follows these sessions too. One array per
  // set of keys, not per slots frame, so the tab does not re-render on every frame.
  // Not an app's wake turn: its session is the app's, viewed read-only here.
  const drivingKeyList = drivingSessions.filter((s) => !isWakeKey(s.key)).map((s) => s.key).join('\n')
  const browserFollowKeys = useMemo(() => (drivingKeyList ? drivingKeyList.split('\n') : []), [drivingKeyList])
  // Their titles, so the big view says which worker's browser it shows.
  const drivingTitles = JSON.stringify(drivingSessions.map((s) => [s.key, sessionDisplayTitle(s)]))
  const browserFollowTitles = useMemo(() => Object.fromEntries(JSON.parse(drivingTitles) as [string, string][]), [drivingTitles])
  // A PREVIEW LINK -- `?dashboard=preview`, the link `dashboard_preview` hands the
  // crewmate to show the person -- opens the side panel on the Dashboard tab, where
  // the staged page is drawn under its preview label. Once per crewmate and strip
  // bucket: the strip re-buckets when the thread's slot confirms, and that bucket's
  // stored focus may be another tab; after that, closing the panel or picking
  // another tab is the person's choice and is not undone while the link is still in
  // the URL. Switching crewmate writes a fresh `?member=`, which drops the request.
  const dashboardPreviewLink = isDashboardPreview(searchParams)
  const focusPanelTab = tabsCtl.setActive
  const previewOpenedFor = useRef('')
  useEffect(() => {
    if (!dashboardPreviewLink) {
      previewOpenedFor.current = ''
      return
    }
    if (!activeMemberName) return
    const opened = JSON.stringify([activeMemberName, activeSlot])
    if (previewOpenedFor.current === opened) return
    previewOpenedFor.current = opened
    if (beside) setDockedOpen(true)
    else setOverlayOpen(true)
    focusPanelTab(CREW_DASHBOARD_TAB_ID)
  }, [dashboardPreviewLink, activeMemberName, activeSlot, beside, setDockedOpen, focusPanelTab, setOverlayOpen])
  // The staged page is gone (kept, applied by the agent, discarded, expired): drop
  // the preview request so the tab shows the live page. Functional, so it edits the
  // URL as it is now; the tab stays open because the link effect only opens it.
  const leaveDashboardPreview = useCallback(() => {
    setSearchParams(withoutDashboardPreview, { replace: true, state: location.state })
  }, [setSearchParams, location.state])
  // A REFRESH opens the Dashboard tab -- the crewmate's page, or the suggestions
  // page when none is adopted -- rather than whatever tab the persisted strip had
  // focused. Once per crewmate per page load, claimed once its slot confirms
  // (`claimDashboardOnLoad`), so a tab the person picks afterwards, in another
  // thread, or on an in-app return, is theirs.
  useEffect(() => {
    if (!activeMemberName) return
    if (!claimDashboardOnLoad(activeMemberName, activeSlot || '')) return
    focusPanelTab(CREW_DASHBOARD_TAB_ID)
  }, [activeMemberName, activeSlot, focusPanelTab])
  // A SESSION LINK -- `?session=<key>` beside `?member=` -- opens the panel on the
  // Sessions tab, which opens that key once the server says it is one of the Bot's
  // sessions (BotSessionsPanelTab). Taken once the thread's slot confirms, after the
  // refresh's Dashboard claim above, then dropped from the URL: which session is
  // open is this page's state.
  const sessionLink = searchParams.get(SESSION_LINK_PARAM) || ''
  const linkMember = searchParams.get(MEMBER_PARAM) ?? ''
  const [linkedSession, setLinkedSession] = useState<{ member: string; root: string; key: string } | null>(null)
  const locationIsCurrent = useRenderedLocationIsCurrent()
  useEffect(() => {
    if (!sessionLink || !confirmedSlot) return
    // The open Bot follows the URL a render late: a link to another Bot waits
    // for that Bot's thread to confirm, or it would be taken against this one.
    if (linkMember !== activeMemberName) return
    // A render that lags a newer navigation must not take the old link or replace
    // the newer entry; it runs again once the router catches up.
    if (!locationIsCurrent()) return
    setLinkedSession({ member: activeMemberName, root: confirmedSlot, key: sessionLink })
    // A session left open in the tab steps aside for the one the link names.
    setOpenPanelSession(null)
    focusPanelTab(CREW_SESSIONS_TAB_ID)
    revealPanelAfterOpen()
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev)
      next.delete(SESSION_LINK_PARAM)
      return next
    }, { replace: true, state: location.state })
  }, [sessionLink, confirmedSlot, linkMember, locationIsCurrent, activeMemberName, setOpenPanelSession, focusPanelTab, revealPanelAfterOpen, setSearchParams, location.state])
  // A link still waiting is the Bot's it named: moving to another Bot drops it.
  useEffect(() => {
    if (linkedSession && linkedSession.member !== activeMemberName) setLinkedSession(null)
  }, [linkedSession, activeMemberName])
  const sessionLinkKey = linkedSession?.root === activeMemberKey ? linkedSession.key : null
  const settleSessionLink = useCallback(() => setLinkedSession(null), [])
  // The overlay scrim hides only the side panel. Profile is a sibling and stays
  // mounted, so closing the overlay is not a schedule-draft exit.
  const requestCloseOverlay = useCallback(() => {
    closeOverlay()
  }, [closeOverlay])
  // An error card's fix in this bot's chat or one of its sessions. Its own
  // Agent harness setting opens here, on the Profile tab; every other fix goes
  // where the chat page sends it. Both leave the Schedules form, so they ask first.
  const openBotCapabilities = useCallback((member: string, fix: CapabilityFix) => {
    const open = fix === 'profile' && member === activeMemberName
      ? () => {
          // As an overlay the panel would cover the card the Profile tab opens in.
          if (!beside) closeOverlay()
          openProfile('profile', 'acp_backend')
        }
      : () => {
          const { to, state } = memberCapabilitiesLink(member, fix)
          navigate(to, { state })
        }
    if (!schedAtStakeRef.current()) { open(); return }
    void schedGuardRef.current().then((ok) => { if (ok) open() })
  }, [activeMemberName, beside, closeOverlay, openProfile, navigate, schedAtStakeRef, schedGuardRef])

  return {
    panelDefaultW, profileCardW, activeMemberKey, tabsCtl, projectDir, hiddenViews, openMemberSideChat, openMemberPins, hostPinError,
    pins, pinsLoading, pinsLoadFailed, jumpToPin, putPinInComposer, unpin,
    activeThreadRunning: activeLiveSlot?.running === true,
    openCrewWorkLog, openBotCapabilities, openCrewView, sessionRoster, retryThreadsFlag, threadsFlagFailed, threadsFlagRetrying,
    threadsOn, openThreadMid, threadsQuery, closeReplyThread, threadHooks, setShownTabId,
    dashboardVisitedFor, closeOverlay, sidePanelOnScreen,
    sidePanelHiddenNow, actionError, setActionError, actionInfo, showActionError, showStopFailed, revealPanelAfterOpen, openArtifact,
    openFile, openWorkingTreeDiff, saveFile, submitComments, runInTerminalScope, openFileGuarded, openFolderGuarded, openArtifactGuarded,
    openSessionGuarded, closedSessionActions, drivingSessions, openPanelSession, openPanelSessionHint, setOpenPanelSession, openSessionInPanel, slotsLoaded,
    panelSessionFocused, setPanelSessionFocused, browserFollowKeys, browserFollowTitles, watchSessionBrowser,
    dashboardPreviewLink, focusPanelTab, leaveDashboardPreview, requestCloseOverlay, activeTabId,
    sessionLinkKey, settleSessionLink,
    ...historySearch,
  }
}

export type MembersPageSidePanelState = ReturnType<typeof useMembersPageSidePanel>

interface MembersPageSidePanelProps {
  layout: MembersPageLayout
  profileCard: MembersPageProfileState
  drawers: MembersPageDrawers
  rosterView: MembersPageRosterView
  thread: MembersPageThreadState
  sidePanel: MembersPageSidePanelState
  profileFlight: MembersPageProfileFlight
  navigation: MembersPageNavigation
  activeName: string
  active: MemberRosterRow
  activeSlug: string
  activeMemberName: string
  appStartSlot: string
}

/** The side panel, docked beside the thread or as an overlay, with the open reply thread over its tabs. */
export function MembersPageSidePanel({
  layout, profileCard, drawers, rosterView, thread, sidePanel, profileFlight, navigation, activeName, active,
  activeSlug, activeMemberName, appStartSlot,
}: MembersPageSidePanelProps) {
  const { t } = useTranslation()
  // Files is the mate's own directory here, which its profile card already
  // calls Workspace; the strip uses the same word.
  const workspaceLabel = t('pages.membersPage.profile_workspace')
  const viewTitles = useMemo(() => ({ files: workspaceLabel }), [workspaceLabel])
  const { roster, isMobile, rosterShown, beside, panelFillWidth } = layout
  const { openProfile, schedGuardRef, schedAtStakeRef, closeDocked } = profileCard
  const { sidePanelX, sidePanelSlideRef, panelSlides } = drawers
  const { activeView, crewmateLabel } = rosterView
  const { activeSlot, activeThreadFailed, confirmedSlot, connected } = thread
  const {
    panelDefaultW, activeMemberKey, tabsCtl, projectDir, hiddenViews, threadsOn, openThreadMid, activeThreadRunning,
    closeReplyThread, setShownTabId, dashboardVisitedFor, closeOverlay, sidePanelOnScreen, sidePanelHiddenNow,
    openFile, openWorkingTreeDiff, saveFile, submitComments, dashboardPreviewLink, leaveDashboardPreview, showActionError, showStopFailed,
    requestCloseOverlay, drivingSessions, openPanelSession, openPanelSessionHint, setOpenPanelSession, openSessionGuarded, slotsLoaded,
    setPanelSessionFocused, historySearchOpen, historySearchOnScreen, setHistorySearchHost, openHistorySearch, closeHistorySearch,
    browserFollowKeys, browserFollowTitles, watchSessionBrowser, sessionLinkKey, settleSessionLink, openBotCapabilities,
    pins, pinsLoading, pinsLoadFailed, jumpToPin, putPinInComposer, unpin,
  } = sidePanel
  const { reduceMotion } = profileFlight
  const { openArtifactInPanel } = navigation
  // A link on the Dashboard tab to a saved artifact or a file in this Bot's
  // workspace opens here in the panel, the way the same link in its chat does;
  // any other link opens outside the app as before (dashboardPanelLinks).
  const openDashboardFile = useCallback((path: string) => { void openFile(path) }, [openFile])
  const openDashboardLink = useDashboardPanelLinkOpener({
    workspaceDir: projectDir,
    slot: confirmedSlot,
    botId: activeSlug,
    botName: crewDisplayName(activeView ?? active),
    openArtifact: openArtifactInPanel,
    openFile: openDashboardFile,
    showRefusal: showActionError,
  })
  // One Dashboard: the existing crew publication is one task view.
  // Preserve its renderer and exact member identity, while the host
  // owns live task summaries, questions and approval controls.
  // The Dashboard tab is the crewmate's own dynamic dashboard -- the page the
  // read resolves for it, its adopted copy or the default template, with every
  // number folded from its crew log. The tab is a standing entry.
  //
  // No card, Contained bar or Expand around it and no Command Center above
  // it: each read as one more container stacked over the one page that
  // matters.
  const dashboardBody = (
    <div className="h-full min-h-0 flex flex-col" data-testid="member-dashboard" aria-label={t('pages.membersPage.dashboard_tab')}>
      {/* Said here only when the MAIN COLUMN is not already saying it:
          that column renders the same sentence while it has no pane
          (`activeSlot` unset), and two live regions saying it at once
          on every cold open is one too many. */}
      {!confirmedSlot && !activeThreadFailed && activeSlot
        ? <p role="status" className="px-4 pt-3 text-sm text-muted">{t('pages.membersPage.opening_thread')}</p>
        : null}
      {activeSlug && activeMemberName && (
        // Keyed per crewmate so the tab remounts on a switch instead of
        // opening the next crewmate on the page held for this one.
        <CrewDashboardTab
          key={JSON.stringify([activeSlug, activeMemberName])}
          slug={activeSlug}
          member={activeMemberName}
          displayName={crewDisplayName(activeView ?? active)}
          avatar={(activeView ?? active)?.avatar}
          // A suggested prompt or a needs-you option lands in this crewmate's chat
          // box; the person sends it. The composer is revealed (focused on
          // desktop) so the result of the click is where the reader looks. A
          // suggested prompt replaces the one before it while untouched...
          onAct={activeSlot ? (text: string) => stageDashboardDraft(activeSlot, text, false) : undefined}
          // ...while a page's reply is added after the others, so several cards are answered in one message.
          onActKeep={activeSlot ? (text: string) => stageDashboardDraft(activeSlot, text, true) : undefined}
          // One click sends it into THIS crewmate's thread, only when the person turned
          // "Send replies in one click" on for it (off, the default: no send is offered,
          // so a page's `send` fills the composer exactly as `act` does and nothing
          // reaches the gateway), and only once the open was confirmed (a send cannot be
          // recalled by the unbind that follows a refused open); never a target the page
          // names; a refusal falls back to the line above. The gateway's own
          // `card_send_off` check stays the enforcement point.
          onSend={confirmedSlot && active.dashboard_card_send === true
            ? (text: string) => sendCardReply(confirmedSlot, text)
            : undefined}
          // The Dashboard's Refresh shows progress until the turn it sent ends: the
          // thread's own running flag, not its sub-agents' or dispatched sessions'.
          running={activeThreadRunning}
          // Badge click opens the Profile tab, where the one-click-send switch is.
          // Guard against an unsaved schedule form in the already-open card:
          // openProfile() increments the nonce which re-mounts the panel.
          // As an overlay (a phone, a narrow window) this panel sits above the
          // thread column the floating card opens in, so it steps aside first;
          // left up, the tap opened a card nobody could see.
          onOpenProfileTab={() => {
            const open = () => {
              if (!beside) requestCloseOverlay()
              openProfile('profile')
            }
            if (!schedAtStakeRef.current()) { open(); return }
            void schedGuardRef.current().then((ok) => { if (ok) open() })
          }}
          onOpenLink={openDashboardLink}
          preview={dashboardPreviewLink}
          onLeavePreview={leaveDashboardPreview}
        />
      )}
    </div>
  )
  // The Sessions chip counts the sessions waiting on the person (a tool
  // approval or an open question), read from the open slots the page already
  // holds: a closed session waits on nobody, so no list read is needed.
  const needsYou = drivingSessions.filter((s) => s.pending_approval || s.needs_input).length
  // With nobody waiting, the chip says how much runs: sessions and background tasks.
  const runningNow = drivingSessions.filter((s) => s.running || s.subagents_running).length + useRunningBotTasks(confirmedSlot || '').length
  // The side panel's host tabs: the dynamic Dashboard, then the Bot's Sessions.
  // The Workspace file browser is the one chat view left unwithheld (see
  // MEMBERS_WITHHELD_VIEWS); together they are the whole strip.
  const leadingTabs: SidePanelLeadingTab[] = [
    {
      id: CREW_DASHBOARD_TAB_ID,
      title: t('pages.membersPage.dashboard_tab'),
      icon: <LayoutDashboard className="lucide-inline" aria-hidden="true" />,
      keepMounted: dashboardVisitedFor === activeMemberKey,
      render: () => dashboardBody,
    },
    {
      id: CREW_SESSIONS_TAB_ID,
      title: t('pages.membersPage.profile_sessions_tab'),
      icon: <Route className="lucide-inline" aria-hidden="true" />,
      badge: needsYou > 0 ? needsYou
        : runningNow > 0 ? <span className="text-[12px] font-normal text-muted"><span aria-hidden="true">{runningNow}</span><span className="sr-only">{t('pages.chat.backgroundTasks.count_running', { count: runningNow })}</span></span> : undefined,
      render: () => (
        <BotSessionsPanelTab
          key={activeMemberKey}
          root={activeMemberKey}
          taskSlot={confirmedSlot || ''}
          onStopFailed={showStopFailed}
          mateName={crewDisplayName(activeView ?? active)}
          header={(activeView ?? active) && <BotSessionListSwitches member={(activeView ?? active)!} displayName={crewDisplayName(activeView ?? active)} />}
          liveSlots={drivingSessions}
          slotsLoaded={slotsLoaded}
          openKey={openPanelSession}
          openHint={openPanelSessionHint}
          onOpenKey={setOpenPanelSession}
          linkKey={sessionLinkKey}
          onLinkSettled={settleSessionLink}
          onOpenInChat={openSessionGuarded}
          onPaneFocusChange={setPanelSessionFocused}
          panelHidden={sidePanelHiddenNow}
          // Only while the panel can show the Preview tab (the thread is
          // confirmed), so Live always lands in this panel.
          onWatchBrowser={confirmedSlot ? watchSessionBrowser : undefined}
          onOpenCapabilities={openBotCapabilities}
        />
      ),
    },
    // The chat's history search, only while it is open. The bot's ChatPane
    // owns it and draws it into this body; kept mounted so a switch to another
    // tab and back keeps the query and the preview. Its close button ends it.
    ...(historySearchOpen ? [{
      id: CREW_HISTORY_SEARCH_TAB_ID,
      title: t('components.chatHistorySearch.title'),
      icon: <Search className="lucide-inline" aria-hidden="true" />,
      keepMounted: true,
      // A phone shows the search full screen with its own Cancel: no tab strip.
      bare: isMobile,
      onClose: closeHistorySearch,
      render: () => <div ref={setHistorySearchHost} {...historySearchHostMarks(historySearchOnScreen)} className="h-full min-h-0 flex flex-col" data-testid="member-history-search-tab" />,
    }] : []),
  ]
  // Everything both placements share. Two different keys do two
  // different jobs here. `slot` is the IDENTITY of the panel's bodies —
  // the key a Browser tab's native WebContentsView, an app frame and
  // every document body are keyed by — so it is the same key the strip
  // is bucketed on (`activeSlot`, the key the LAST successful open
  // confirmed) and it holds steady through a re-POST: the transient
  // withdrawal while a thread is being revalidated (a routine WS
  // reconnect re-POSTs) must hide the slot-bound views, not re-key them
  // — a Browser body re-keyed to '' and back would `close()` its live
  // WebContentsView and lose history and form state. WHICH views may be
  // offered is `hiddenViews`' job, gated on `confirmedSlot`: until the
  // CURRENT open's POST confirms the key (and after a refusal) every
  // slot-bound view is withheld, so nothing can be dispatched against a
  // key the endpoint may refuse; the document actions above bind to
  // `confirmedSlot` for the same reason. No bottom dock: this page has
  // no bottom grid row for it to move into.
  const panelProps = {
    backgroundTasksBar: false,
    tabsCtl,
    slot: activeSlot,
    // The member is the chat's identity while its slot is still being
    // confirmed, so a resize started before the POST answers lands on
    // the confirmed key, and one that spans a member switch does not.
    slotOwner: active?.name,
    // Sizes are SAVED only under the confirmed key: `activeSlot` holds
    // its last good key through a refusal, and that key now belongs to
    // another session, whose remembered size a drag here must not take.
    persistSlot: confirmedSlot,
    appStartSlot,
    // The width, though, is the page's own, whatever thread the bot is on: a
    // wake or a check-in starts a new thread, and a drag in a Sessions chat
    // must not resize this panel.
    widthKey: BOTS_SIDE_PANEL_WIDTH_KEY,
    hiddenViews,
    viewTitles,
    browserFollowKeys,
    browserFollowTitles,
    onActiveTabChange: setShownTabId,
    // The + menu's Search: the bot chat's own history search.
    onOpenHistorySearch: openHistorySearch,
    pins,
    pinsLoading,
    pinsLoadFailed,
    onJumpToPin: jumpToPin,
    onPutPinInComposer: putPinInComposer,
    onUnpin: unpin,
    projectDir,
    onFileOpen: openFile,
    onOpenWorkingTreeDiff: openWorkingTreeDiff,
    onArtifactOpen: openArtifactInPanel,
    onFileSave: saveFile,
    // Document tabs take inline comments here as on the chat page; their
    // Submit lands in this crewmate's chat (`submitComments`) and is
    // disabled while the gateway is offline.
    onSubmitComments: submitComments,
    connected,
    leadingTabs,
    slotTitle: crewDisplayName(activeView ?? active),
    canDockBottom: false,
    defaultWidth: panelDefaultW,
  }
  // ONE SidePanel instance for both placements. Docked and overlay differ
  // only in the wrapper (an in-flow column vs a fixed sheet below the
  // 42px app topbar) and in the motion axis (the chat page's width
  // reveal vs a slide from the right edge), so they share one keyed
  // element and the panel is never remounted by a placement flip — a
  // live Browser tab's WebContentsView, like an app tab's frame, does
  // not survive a remount. For the same reason a CLOSED overlay stays
  // MOUNTED and hidden while such a tab exists (`shouldMountSidePanel`
  // / `isSidePanelHidden`, the chat page's exact rule); with no live
  // tab it unmounts on close, which preserves the exit motion. Both
  // axes are named in every target — see sidePanelDockMotion for why an
  // axis left out of `animate` freezes at its last value.
  // Two nested motion elements in BOTH placements so the SidePanel
  // instance is the same React subtree whichever way it is shown. Docked:
  // the outer is the chat page's width reveal and the inner is inert.
  // Overlay: the outer is a full-bleed SCRIM below the 42px app topbar
  // (fades in; a click on it closes the overlay — the whole chat column
  // is dimmed rather than left peeking out as a sliver beside the panel,
  // which read as a rendering fault) and the inner slides the panel in
  // from the right edge. Both axes are named in every target — see
  // sidePanelDockMotion for why an axis left out of `animate` freezes.
  // `panelSlides`: the phone, or a desktop trackpad drag in progress. While it
  // holds, the panel is a sheet on the right edge driven by `sidePanelX` (the
  // finger's, then the settle's), in either desktop placement; the column takes
  // it back once the drag has settled open.
  const deskSlides = panelSlides && !isMobile
  // The render that hands a settled drag back to its placement must not run the
  // column's 180ms width reveal: the chat's spacer already stands at that width,
  // so an animated swap would be the very step the spacer removes.
  const wasDeskSliding = useRef(false)
  const instantPlacement = deskSlides || wasDeskSliding.current
  useEffect(() => { wasDeskSliding.current = deskSlides })
  const outerMotion = deskSlides
    // Desktop drag: the docked column's reveal left a px width on this element,
    // which would pin the sheet to the left edge. Fill the row at once instead.
    ? { initial: false as const, animate: { opacity: 1, width: '100%', height: '100%' }, exit: { opacity: 1 } }
    : panelSlides
    // The inner slide is the whole motion, so the outer neither fades nor dims.
    ? { initial: false as const, animate: { opacity: 1 }, exit: { opacity: 1 } }
    : beside
      ? dockMotion
      : {
        initial: { opacity: 0, width: 'auto', height: '100%' },
        animate: { opacity: 1, width: 'auto', height: '100%' },
        exit: { opacity: 0, width: 'auto', height: '100%' },
      }
  const innerMotion = beside
    ? { initial: { x: 0 }, animate: { x: 0 }, exit: { x: 0 } }
    : { initial: { x: '100%' }, animate: { x: 0 }, exit: { x: '100%' } }
  return (
    <AnimatePresence initial={false}>
                  {sidePanelOnScreen && (
                    <motion.div
                      key="member-side-panel"
                      id="member-side-panel"
                      initial={outerMotion.initial}
                      animate={outerMotion.animate}
                      exit={outerMotion.exit}
                      transition={instantPlacement ? { duration: 0 } : { duration: 0.18, ease: [0.2, 0, 0, 1] }}
                      className={panelSlides
                        ? isMobile
                          ? `fixed ${historySearchOnScreen ? 'top-safe z-[60]' : 'top-safe-offset-[42px] z-40'} bottom-safe inset-x-safe-shell flex justify-end`
                          // Desktop drag: no scrim, and the uncovered chat keeps its pointer.
                          : 'fixed top-safe-offset-[42px] bottom-safe inset-x-safe-shell z-40 flex justify-end pointer-events-none [&>*]:pointer-events-auto'
                        : beside
                        ? 'h-full overflow-visible flex justify-end shrink-0'
                        /* Both placements are dismissable, and the overlay carries a
                           second dismiss on top of the strip's close: the scrim,
                           the drawer convention. On a phone the panel is
                           given a `fillWidth` that accounts for the side insets;
                           on a tablet-width window the panel keeps its own
                           (resizable, persisted) width against the dimmed chat. */
                        // The history search in front covers the topbar too on a
                        // phone, so only its own field and Cancel are at the top.
                        : isMobile && historySearchOnScreen
                        ? 'fixed top-safe bottom-safe inset-x-safe-shell z-[60] flex justify-end bg-bg'
                        : 'fixed top-safe-offset-[42px] bottom-safe inset-x-safe-shell z-40 flex justify-end bg-bg/60 backdrop-blur-xs'}
                      style={sidePanelHiddenNow ? { display: 'none' } : undefined}
                      // The scrim dismisses only the side panel. The Profile card is a
                      // sibling and stays mounted, including any schedule draft it holds.
                      onClick={beside || (panelSlides && !isMobile) ? undefined : (e) => { if (e.target === e.currentTarget) requestCloseOverlay() }}
                      data-testid="member-side-panel"
                      data-placement={beside ? 'docked' : 'overlay'}
                      data-sliding={panelSlides && !isMobile ? 'true' : undefined}
                      // A native Browser view cannot follow a slide that only
                      // moves the panel: hidden (kept) until it docks.
                      data-native-overlay={panelSlides && !isMobile ? '' : undefined}
                    >
                      <motion.div
                        // Always attached: a motion element binds its ref once, at
                        // mount, so a ref handed over only when a drag starts on an
                        // already-mounted overlay never lands, and the drag's travel
                        // fell back to the window width.
                        ref={sidePanelSlideRef}
                        // Sliding: the offset is the finger's and the settle's
                        // (`sidePanelX`), so no enter/exit of its own competes.
                        {...(panelSlides
                          ? { style: { x: sidePanelX } }
                          : { initial: innerMotion.initial, animate: innerMotion.animate, exit: innerMotion.exit })}
                        transition={{ duration: 0.18, ease: [0.2, 0, 0, 1] }}
                        className={`h-full flex justify-end relative${beside && !panelSlides ? '' : ' max-w-full'}${isMobile ? ' bg-bg' : ''}`}
                        data-testid="member-side-panel-slide"
                      >
                        {/* The open reply thread covers the panel's tabs while it is on
                            screen and slides away on close, so the tabs the user had are
                            where they left them. `mb-2` + `rounded-l-xl` match the
                            panel's own frame (SidePanel's root) so the thread reads as
                            the panel showing something else, not a second panel. */}
                        <AnimatePresence initial={false}>
                          {threadsOn && openThreadMid && confirmedSlot && (
                            <motion.div
                              key={`thread-${openThreadMid}`}
                              initial={reduceMotion ? { opacity: 1 } : { x: 24, opacity: 0 }}
                              animate={{ x: 0, opacity: 1 }}
                              exit={reduceMotion ? { opacity: 0 } : { x: 24, opacity: 0 }}
                              transition={{ duration: 0.18, ease: [0.2, 0, 0, 1] }}
                              className={`absolute inset-0 z-20 overflow-hidden ${beside ? 'mb-2 rounded-l-xl border-l border-t border-b border-border' : ''}`}
                              style={beside ? { inset: 0, bottom: 8 } : undefined}
                            >
                              <ThreadPanel
                                slot={confirmedSlot}
                                mid={openThreadMid}
                                crewmateName={activeName}
                                crewmateLabel={crewmateLabel}
                                onClose={closeReplyThread}
                              />
                            </motion.div>
                          )}
                        </AnimatePresence>
                        <SidePanel
                          {...panelProps}
                          panelHidden={sidePanelHiddenNow}
                          /* Both placements are dismissable, so both hand the panel
                             an onClose: the strip renders its close control and
                             Escape inside a view answers. Docked it hides the
                             column and the thread takes the full width; as an
                             overlay the scrim is a second dismiss, the drawer
                             convention. `extraReserveW` keeps the live roster width
                             plus the page's gaps clear on top of the shell reserve,
                             so a drag can never fold the thread to nothing (the
                             contract the old drawer's reserveWidth carried).
                             Overlay: the panel covers the thread, so nothing to
                             reserve. */
                          onClose={beside ? closeDocked : closeOverlay}
                          extraReserveW={beside && rosterShown ? roster.width + PANEL_GAPS_W : 0}
                          /* Phone only: the panel fills the space inside the side
                             insets. Off the phone it sizes itself. */
                          fillWidth={panelFillWidth}
                          overlay={!beside}
                          // The Dashboard chip is a guide target (`members.dashboard-tab`).
                          segments={[{ key: CREW_DASHBOARD_TAB_ID, label: t('pages.membersPage.dashboard_tab'), ...uiLocation('members.dashboard-tab') }]}
                        />
                      </motion.div>
                    </motion.div>
                  )}
                </AnimatePresence>
  )
}
