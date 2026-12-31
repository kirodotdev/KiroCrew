/**
 * Where the Crewmates page's columns sit: the roster's width, pin and fold, the
 * phone top bar's state, whether the side panel docks beside the thread or
 * overlays it, and which of the two visibility flags is the live one.
 *
 * The `MembersPage` facade calls each hook here at the point its code sits in
 * the page's hook order, which `MembersPage.owners.test.tsx` pins: React runs
 * a component's effects in registration order, so moving one is a behaviour
 * change even when every test of the moved code still passes.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type SetStateAction } from 'react'
import { isAssistantMember } from '../../lib/assistantMember'
import { usePersistedBool } from '../../hooks/usePersistedBool'
import { safeGetItem, safeGetSessionItem, safeRemoveItem, safeRemoveSessionItem, safeSetItem } from '../../utils/safeStorage'
import { useIsMobile } from '../../hooks/useIsMobile'
import { hasNoCrewmates } from './rosterFilter'
import { useMobileRosterBar, type MobileRosterBarState } from '../../components/MobileNavRailContext'
import { SIDE_PANEL_MIN_W } from '../chat/LazySidePanel'
import { useSafeAreaSideX } from '../../lib/safeAreaSideX'
import { useColumnResize } from '../../hooks/useColumnResize'
import { loadRosterWidth, panelChrome, panelSitsBeside, ROSTER_MAX, ROSTER_MIN, ROSTER_WIDTH_KEY } from './membersPageModel'
import { type MembersPageRosterRead } from './useMembersPageRoster'
import { type MembersPageTeamsRead } from './useMembersPageTeams'
import { useOpenChannel } from './botMessaging/useBotMessaging'
import { useListAutoFold } from '../../hooks/useListAutoFold'
import { useRailWidth } from '../../hooks/useRailWidth'
import { shouldFoldList, workWidthWithList } from '../chat/workLayout'

/** Whether the DOCKED side panel is shown, for a crewmate with no choice of its
 *  own (`MEMBER_PANEL_OPEN_PREFIX`). Read, live-synced across tabs, never
 *  written by a toggle: it holds the default, or a page-wide choice already
 *  saved under it. */
const PANEL_OPEN_KEY = 'mc-members-panel-open'

/** One crewmate's own docked-panel choice, `mc-members-panel-open:<name>`, so
 *  switching crewmates shows each one's panel as it was left there, the way the
 *  chat page keeps one flag per chat (`mc-activity-open:<slot>`). Keyed by the
 *  member NAME, not the slot key: the slot is unknown until the thread POST
 *  confirms it, and the name is what the route carries. Not swept by
 *  `utils/storageGc.ts`, whose prefixes are keyed by session id.
 *  shortcut: a removed crewmate's key stays in localStorage; add a sweep if
 *  rosters ever churn. */
const MEMBER_PANEL_OPEN_PREFIX = 'mc-members-panel-open:'

function readMemberPanelOpen(name: string): boolean | null {
  if (!name) return null
  const v = safeGetItem(MEMBER_PANEL_OPEN_PREFIX + name)
  return v === null ? null : v === '1'
}

/** The Assistant's docked panel choice, hidden until the user opens it. The
 *  Assistant is the landing chat for a first-time user, so its page opens on
 *  the conversation alone; opening the panel there is remembered here without
 *  moving the choice every other crewmate reads from `PANEL_OPEN_KEY`. */
const ASSISTANT_PANEL_OPEN_KEY = 'mc-members-assistant-panel-open'

/** Whether the OVERLAID side panel is up, on a desktop window too narrow to
 *  dock it (issue #27334). Its own key, apart from `PANEL_OPEN_KEY`: dismissing
 *  the narrow overlay must not hide the docked column the next time the window
 *  widens. A visit wide enough to dock clears it, so an old overlay cannot lie
 *  in wait and pop over the thread later. The Assistant keeps its own, as it
 *  does for the docked column. A phone never reads or writes either: there the
 *  overlay fills the viewport, so it stays a per-visit choice. */
const OVERLAY_OPEN_KEY = 'mc-members-overlay-open'
const ASSISTANT_OVERLAY_OPEN_KEY = 'mc-members-assistant-overlay-open'

/** Whether the roster column is open beside the thread. Kept per browser
 *  (localStorage), so a reload and a new tab open it the way it was left. */
export const ROSTER_PINNED_KEY = 'mc-members-roster-pinned'

/** The removed "Keep the roster open on the Bots page" switch. A browser that
 *  had it on starts with the roster open; the key is read once, then dropped.
 *  The pin itself used to live in this tab's sessionStorage under
 *  `ROSTER_PINNED_KEY`; a tab that had it pinned keeps it the same way.
 *  shortcut: delete this migration once old installs have had a release to run it. */
const LEGACY_ROSTER_KEEP_OPEN_KEY = 'mc-members-roster-keep-open'

function readRosterPinned(): boolean {
  const saved = safeGetItem(ROSTER_PINNED_KEY)
  const keepOpen = safeGetItem(LEGACY_ROSTER_KEEP_OPEN_KEY)
  const tabPin = safeGetSessionItem(ROSTER_PINNED_KEY)
  if (keepOpen === null && tabPin === null) return saved === '1'
  const pinned = saved !== null ? saved === '1' : keepOpen === '1' || tabPin === '1'
  // The old keys go only once the new one holds the answer, so a full
  // localStorage keeps them for a later mount instead of losing the pin.
  if (saved !== null || safeSetItem(ROSTER_PINNED_KEY, pinned ? '1' : '0')) {
    if (keepOpen !== null) safeRemoveItem(LEGACY_ROSTER_KEEP_OPEN_KEY)
    if (tabPin !== null) safeRemoveSessionItem(ROSTER_PINNED_KEY)
  }
  return pinned
}

interface MembersPageLayoutOptions {
  rosterRead: MembersPageRosterRead
  teamsRead: MembersPageTeamsRead
  activeName: string
}

/** Column placement: roster width, pin and fold; panel docked or overlaid, and shown. */
export function useMembersPageLayout({ rosterRead, teamsRead, activeName }: MembersPageLayoutOptions) {
  const { loaded, loadError, members } = rosterRead
  const { teamsQ, urlTeam, activeTeam } = teamsRead
  const channelOpen = useOpenChannel() !== null
  // Roster width is user-adjustable on md+ (drag handle on the right edge),
  // mirroring the chat sidebar. Below md the roster is full-width single-pane
  // and the stored width is simply unused. Clamp + persist live in the shared
  // useColumnResize hook — the same primitive every resizable column uses.
  const roster = useColumnResize(ROSTER_WIDTH_KEY, loadRosterWidth, ROSTER_MIN, ROSTER_MAX)
  // Where the side panel lives. Wide enough (see panelSitsBeside) it is a
  // column beside the thread, hidden and shown by the header toggle and by the
  // panel's own close control — the chat page's panel, docked. Narrower, it is
  // an overlay the same toggle opens, because a column that narrow would fold
  // the thread to nothing. The window width is tracked live (not sampled at
  // mount) so crossing the boundary re-docks.
  const isMobile = useIsMobile()
  const [winW, setWinW] = useState(() => (typeof window !== 'undefined' ? window.innerWidth : 0))
  useEffect(() => {
    const onResize = () => setWinW(window.innerWidth)
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [])
  // The roster column is folded into the header's crewmate switcher while a
  // thread is open (crewmate-panel IA), so it reserves no width then — unless
  // the user pinned it back beside the thread from the switcher's "Show the
  // full roster" action. The switcher lists crewmates only; team headers, New
  // team, the star, the filters and the sort live on the roster column, and on
  // desktop (where the thread's back control is hidden and a bare /members
  // reopens a crewmate) this pin is the one way to reach them. It is kept per
  // browser (ROSTER_PINNED_KEY), so the roster opens as it was last left, after
  // a reload and in a new tab. A phone mount ignores it: its roster is a drawer
  // with no pinned column, and a pin there would draw the roster as the whole
  // page on the landing's first frame. Picking a row keeps the pin; the roster
  // header's close control lifts it, and clicking the switcher chip sets it. A
  // TEAM view is not folded: it draws no switcher and its Back is `md:hidden`,
  // so on desktop the roster column is the only way out of
  // `/members?team=<id>` and stays beside the pane there, pinned or not.
  const [rosterPinned, setRosterPinned] = useState(() => !isMobile && readRosterPinned())
  // A desktop landing that has not opened its crewmate YET. The URL sync
  // effect (useMembersPageNavigation.ts) opens one on every desktop visit that names no team (the
  // URL's member, else the remembered or last-chatted one), but an effect runs
  // after paint, so `activeName` is '' on the first frame even when the
  // roster is cached. Read as "nothing open", that frame drew the full roster
  // column and the next one folded it: the flash on every switch to this tab.
  // Treated as already folded until the open lands. Not pending once the
  // effect can open no one: a failed read, an empty roster (the hero), or a
  // team view. A phone lands the same way, so it waits the same way: its
  // roster would otherwise draw as the page for that frame, then slide into
  // the drawer.
  const landingPending =
    !activeName && !urlTeam && !loadError && !(loaded && hasNoCrewmates(members))
  const rosterFolded = (!!activeName || landingPending) && !rosterPinned
  // Phone: tell the shell which top bar this page needs (see
  // `MobileRosterBarContext`). `open` once a crewmate or team is on screen,
  // with its header in the bar; `pending` while one is still being read (the
  // landing, or a `?team=` link before the teams read answers), which keeps
  // the single bar and the shell's nav-drawer swipe; `roster` for the bare
  // roster, which has no drawer and needs the regular bar's logo. A `?team=` link the teams read failed on,
  // or that names no team, opens nothing. A layout effect, so the shell
  // re-renders before paint; `roster` on unmount, so a page taken down by its
  // error boundary does not keep the navigation hidden.
  const reportRosterBar = useMobileRosterBar()
  const teamPending = !!urlTeam && !activeTeam && teamsQ.data === undefined && !teamsQ.isError
  const rosterBar: MobileRosterBarState = activeName || activeTeam || channelOpen
    ? 'open'
    : landingPending || teamPending ? 'pending' : 'roster'
  useLayoutEffect(() => {
    if (!reportRosterBar || !isMobile) return
    reportRosterBar(rosterBar)
  }, [reportRosterBar, isMobile, rosterBar])
  useLayoutEffect(() => (reportRosterBar ? () => reportRosterBar('roster') : undefined), [reportRosterBar])
  const rosterShown = !rosterFolded
  // The switcher chip fades out while the pin holds (the column IS its list),
  // so each of the two controls that flip the pin goes away under the press:
  // the chip's footer action, and the column's own X. Each asks for focus to
  // move to what replaced it -- the column's search, then the chip again --
  // so a keyboard user is not dropped on the page body.
  const rosterAsideRef = useRef<HTMLElement>(null)
  const switcherSlotRef = useRef<HTMLDivElement>(null)
  const pinFocusRef = useRef<'roster' | 'chip' | null>(null)
  const setRosterPin = useCallback((pinned: boolean) => {
    pinFocusRef.current = pinned ? 'roster' : 'chip'
    safeSetItem(ROSTER_PINNED_KEY, pinned ? '1' : '0')
    setRosterPinned(pinned)
  }, [])
  useEffect(() => {
    const target = pinFocusRef.current
    pinFocusRef.current = null
    if (target === 'roster' && rosterPinned) rosterAsideRef.current?.querySelector('input')?.focus()
    if (target === 'chip' && !rosterPinned) switcherSlotRef.current?.querySelector('button')?.focus()
  }, [rosterPinned])
  const insetX = useSafeAreaSideX()
  const beside = panelSitsBeside({ winW: winW - insetX, rosterW: rosterShown ? roster.width : 0, isMobile })
  // On a phone the overlay must FILL its scrim. SidePanel's own mobile
  // fallback is `width: 100%`, which cannot resolve here: the overlay's inner
  // wrapper is a shrink-to-fit flex item, so a percentage child falls back to
  // the panel's max-content width and the panel lands at SIDE_PANEL_MIN_W
  // with a dimmed sliver of the thread showing beside it (issue #9979). The
  // chat page hands its panel an explicit px width for exactly this reason
  // (sidePanelFillWidth's mobile branch); this is that branch. `undefined` off
  // the phone, where the panel keeps its own resizable width in both
  // placements — the docked/overlay split is panelSitsBeside's, not this.
  const panelFillWidth = isMobile ? Math.max(SIDE_PANEL_MIN_W, winW) - insetX : undefined
  const onAssistant = useMemo(() => {
    const open = members.find((m) => m.name === activeName)
    return !!open && isAssistantMember(open)
  }, [members, activeName])
  // `overlayOpen` is overlay-mode state only. On a desktop window it is
  // remembered (OVERLAY_OPEN_KEY); on a phone it is per visit.
  const [memberOverlaySaved, setMemberOverlaySaved] = usePersistedBool(OVERLAY_OPEN_KEY, false)
  const [assistantOverlaySaved, setAssistantOverlaySaved] = usePersistedBool(ASSISTANT_OVERLAY_OPEN_KEY, false)
  const [phoneOverlayOpen, setPhoneOverlayOpen] = useState(false)
  const overlayOpen = isMobile ? phoneOverlayOpen : onAssistant ? assistantOverlaySaved : memberOverlaySaved
  const setOverlayOpen = isMobile ? setPhoneOverlayOpen : onAssistant ? setAssistantOverlaySaved : setMemberOverlaySaved
  // Reset it whenever the panel docks (a widening window, a narrower roster),
  // so an open overlay does not lie in wait and pop back over the thread the
  // moment the window narrows again -- this visit or a later one.
  useEffect(() => {
    if (!beside) return
    setPhoneOverlayOpen(false)
    setMemberOverlaySaved(false)
    setAssistantOverlaySaved(false)
  }, [beside, setMemberOverlaySaved, setAssistantOverlaySaved])
  // Docked visibility, persisted and cross-window synced, shown by default so
  // the page opens the way it always has. Kept SEPARATE from `overlayOpen`
  // because the two placements answer different questions — whether the
  // permanent column is wanted at all, and whether the drawer is up right now
  // — so dismissing the drawer must not also hide the column the next time the
  // window widens.
  // Per crewmate: its own saved choice, else the bare key (shown by default).
  // A toggle writes the crewmate's own key only, so closing the panel on one
  // crewmate leaves every other crewmate's panel as it was. A `Map`, not an
  // object, so a crewmate named after an `Object.prototype` key (`constructor`)
  // never reads an inherited value in place of its saved choice.
  const [lastDockedOpen] = usePersistedBool(PANEL_OPEN_KEY, true)
  const [ownDockedOpen, setOwnDockedOpen] = useState<ReadonlyMap<string, boolean>>(() => new Map())
  // Cross-window sync, as the bare key has through usePersistedBool: another
  // window's toggle (the DOM `storage` event) replaces this window's cached
  // choice for that crewmate, a removed key drops it, and a cleared store
  // drops them all. Nothing received is written back.
  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (e.key === null) { setOwnDockedOpen(new Map()); return }
      if (!e.key.startsWith(MEMBER_PANEL_OPEN_PREFIX)) return
      const name = e.key.slice(MEMBER_PANEL_OPEN_PREFIX.length)
      setOwnDockedOpen((m) => {
        const next = new Map(m)
        if (e.newValue === null) next.delete(name)
        else next.set(name, e.newValue === '1')
        return next
      })
    }
    window.addEventListener('storage', onStorage)
    return () => window.removeEventListener('storage', onStorage)
  }, [])
  const memberOwnDocked = useMemo(
    () => ownDockedOpen.get(activeName) ?? readMemberPanelOpen(activeName),
    [ownDockedOpen, activeName],
  )
  const memberDockedOpen = memberOwnDocked ?? lastDockedOpen
  const setMemberDockedOpen = useCallback((next: SetStateAction<boolean>) => {
    const value = typeof next === 'function' ? next(memberDockedOpen) : next
    if (!activeName) return
    safeSetItem(MEMBER_PANEL_OPEN_PREFIX + activeName, value ? '1' : '0')
    setOwnDockedOpen((m) => (m.get(activeName) === value ? m : new Map(m).set(activeName, value)))
  }, [activeName, memberDockedOpen])
  const [assistantDockedOpen, setAssistantDockedOpen] = usePersistedBool(ASSISTANT_PANEL_OPEN_KEY, false)
  const dockedOpen = onAssistant ? assistantDockedOpen : memberDockedOpen
  const setDockedOpen = onAssistant ? setAssistantDockedOpen : setMemberDockedOpen
  const { panelVisible, showOpener } = panelChrome({ beside, dockedOpen, overlayOpen })
  // Bots fold like Sessions: the pinned roster lifts into the header switcher when the work
  // container is narrower than 800px with the panel open (480px closed), and returns with room.
  const railW = useRailWidth()
  const rosterPinnedRef = useRef(rosterPinned)
  rosterPinnedRef.current = rosterPinned
  const getRosterPinned = useCallback(() => rosterPinnedRef.current, [])
  useListAutoFold({
    active: !isMobile,
    fold: shouldFoldList(workWidthWithList(winW, insetX, railW, roster.width), panelVisible),
    getPinned: getRosterPinned, setPinned: setRosterPinned, storageKey: ROSTER_PINNED_KEY,
  })

  return {
    roster, isMobile, winW, rosterPinned, landingPending, rosterFolded, rosterBar, rosterShown, rosterAsideRef,
    switcherSlotRef, setRosterPin, beside, panelFillWidth, overlayOpen,
    setOverlayOpen, dockedOpen, setDockedOpen, panelVisible, showOpener,
  }
}

export type MembersPageLayout = ReturnType<typeof useMembersPageLayout>
