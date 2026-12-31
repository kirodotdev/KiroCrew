import { lazy, Suspense, useEffect, useState, useCallback, useMemo, useRef, type HTMLAttributes, type MutableRefObject, type RefObject } from 'react'
import { createPortal } from 'react-dom'
import { OverlayPortal, useCloseWhenCrewHidden, useLocalCrewHidden } from '../../components/overlayRoot'
import { useLocation, useNavigate, useNavigationType } from 'react-router-dom'
import { useMotionValue } from 'framer-motion'
import { AlertTriangle } from 'lucide-react'
import { useAppSelector, useAppDispatch } from '../../store'
import { ackNotification } from '../../store/notificationsSlice'
import { localCovered, setActiveId } from '../../store/instancesSlice'
import { useIsMobile } from '../../hooks/useIsMobile'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../../hooks/useEscapeLayer'
import { escapeFromAnotherDialog } from '../../components/chat-input/escapeOwners'
import { useExplorePreview } from '../../hooks/usePreviewFlag'
import { useAckCronNotesInView } from '../../hooks/useAckCronNotesInView'
import { useCrewWindow } from '../../pages/chat/crew-window/crewWindowStore'
import { animateDrawer, registerDrawerTargets, takeOverDrawer } from '../../hooks/useDrawerSwipe'
import { useGuardedLeave } from '../../components/NavigationLeaveGuard'
import ErrorBoundary from '../../components/ErrorBoundary'
import AskAgentButton from '../../components/AskAgentButton'
import { useFeedFocusOnDetailClose } from '../../components/notifications/feedFocus'
import { inboxRowToggle } from '../../components/notifications/inboxRow'
import NotificationBanner from '../../components/notifications/NotificationBanner'
import HiddenProfilesNotice from '../../components/notifications/HiddenProfilesNotice'
import FileMenuResultToast from '../../components/notifications/FileMenuResultToast'
import GuideLinkNotice from '../../guide/guideLinkNotice'
import MilestoneNoticeToast from '../../components/milestones/MilestoneNoticeToast'
import { recordEvent } from '../../rum'
import { i18nT } from '../../i18n/t'
import { uiLocation } from '../../uiLocations/uiLocation'
import { whenIdle } from '../../lib/whenIdle'
import { setSheetCoversTranscript } from '../../lib/sheetCover'
import { useContainerWidth } from '../../hooks/useContainerWidth'
import { loadNotificationDetail, loadNotificationFeed, loadNotificationInbox } from '../../components/notifications/notificationSheetLoad'
import type { NotificationInboxData } from '../../components/notifications/useNotificationInbox'
import { useInboxLeaves } from '../../components/notifications/useInboxLeaves'
import { useRepeatPressGuard } from '../../components/notifications/repeatPressGuard'
import { smartNotificationOn } from '../../utils/smartNotification'
import { useShownNotes } from '../../components/notifications/useShownNotes'
import { inboxItemForNote, type InboxItem } from '../../components/notifications/notificationInboxModel'

// The sheet's feed and detail card are not on the dashboard's first load:
// they are warmed once the page is idle after boot (notificationSheetLoad.ts),
// so the first opening finds them loaded and the slide never shows an empty
// column. Opened before then, the sheet's own load is the demanded one. A
// chunk that fails to load is caught by the sheet's boundary below, like any
// other crash inside it.
const NotificationFeed = lazy(() => loadNotificationFeed())
const NotificationDetailPanel = lazy(() => loadNotificationDetail())
const NotificationInbox = lazy(() => loadNotificationInbox())
/** The narrowest pane that holds the 400px list, its 8px gap and a card worth reading beside it. */
export const INBOX_CARD_BESIDE_MIN_PX = 400 + 8 + 420
/** The inbox's backing wears the detail card's material: the opaque card surface,
 *  its border, radius and shadow, so nothing on the page reads through. */
export const INBOX_BACKING_CLASS = 'bg-card border border-border rounded-xl shadow-xl'
const NotificationInboxCard = lazy(() => loadNotificationInbox().then(m => ({ default: m.NotificationInboxCard })))
/** Focus goes back to the row a closed card showed, once the list is on screen again:
 *  on a narrow pane the card lies over the list, which takes no focus until it is gone. */
function focusInboxRow(popoverRef: RefObject<HTMLElement | null>, id: string): void {
  requestAnimationFrame(() => inboxRowToggle(popoverRef.current, id)?.focus())
}
/** At most this long after boot, the feed and detail card are warmed. */
const SHEET_WARM_IDLE_TIMEOUT_MS = 3000

/**
 * Desktop width of the notification sheet, in px.
 *
 * Stated as a constant because the PARKED offset is derived from it, and a
 * parked offset that disagrees with the rendered width is not a cosmetic
 * mismatch: too small leaves a strip of the sheet on screen before the
 * entrance starts, too large stretches the entrance over travel the sheet
 * never occupies. Tailwind cannot take an interpolated class, so the `w-[400px]`
 * literal below is the second spelling — `App.notificationSheetExit.test.tsx`
 * pins the two together.
 */
const NC_SHEET_DESKTOP_W = 400
/** Extra travel past the sheet's own width so its shadow clears the edge too —
 *  what `translateX(calc(100% + 20px))` used to spell. */
const NC_SHEET_CLEARANCE = 20
/**
 * Backstop for the exit phase ONLY.
 *
 * `animateDrawer` reports arrival on every path it has — finish, browser-cancel,
 * and the main-thread fallback it takes when there is no element or no
 * `Element.animate` — so the unmount is normally driven by that callback and
 * this timer never fires. It exists because a stuck `closing` phase would leave
 * the bell inert (a tap during the exit is deliberately a no-op, see the
 * `toggle` below), and it is deliberately far longer than the 240ms exit
 * settle: a tight value would race the animation it is meant to outlive.
 */
const NC_CLOSE_BACKSTOP_MS = 1000

/**
 * True when the press landed on `el`'s own classic scrollbar.
 *
 * The one thing a material selector cannot express: a scrollbar hit-tests to
 * the element it scrolls, so a press on the list's 6px thumb has the SAME
 * target as a press on the empty strip below the last card. Only the pointer
 * position tells them apart — the client box excludes the bar, so a pointer
 * outside it (past the right edge, or the left edge under RTL where
 * `clientLeft` already counts the bar) is on the bar. Overlay scrollbars take
 * no layout space and cannot be told apart this way, but this dashboard styles
 * `::-webkit-scrollbar`, which makes every Chromium and WebKit bar a classic
 * one. Nothing to detect while the content does not overflow — which also
 * covers a DOM with no layout at all, where every box measures zero.
 */
function onOwnScrollbar(el: Element, e: MouseEvent): boolean {
  const r = el.getBoundingClientRect()
  const x0 = r.left + el.clientLeft
  const y0 = r.top + el.clientTop
  const onVerticalBar = el.scrollHeight > el.clientHeight && (e.clientX < x0 || e.clientX >= x0 + el.clientWidth)
  const onHorizontalBar = el.scrollWidth > el.clientWidth && (e.clientY < y0 || e.clientY >= y0 + el.clientHeight)
  return onVerticalBar || onHorizontalBar
}

/**
 * A press inside the popover that hit the sheet's own background rather than
 * something on it.
 *
 * The sheet is transparent by design: the panel paints nothing and every
 * readable element is a floating card, so the popover's box says nothing about
 * what the user pressed. On a phone that box is the whole viewport under the
 * top bar, on desktop it is the 400px column — so judging a press by the box
 * left the strip below the last card inert while the identical-looking strip
 * left of the column dismissed, and on a phone left nothing but the bell to
 * dismiss with. A press is judged by what it landed on instead. "On it" means
 * a card (`notif-material`, the index.css hook every card already carries), a
 * row, the detail panel (`data-nc-material`) or any control — those keep the
 * sheet; anything else inside the popover is its background and dismisses
 * exactly like a press outside would. Labels that float directly on the
 * background (group headings, the empty inbox) are background too — they are
 * not cards and hold nothing to press. Judged for the pointerdown and again
 * for the click that completes it.
 */
function isSheetBackgroundPress(target: Element, e: MouseEvent): boolean {
  if (target.closest('.notif-material, [data-notif-row], [data-nc-material], button, a, input, textarea, select, [role="button"]')) return false
  return !onOwnScrollbar(target, e)
}

/**
 * The notification sheet the top-bar bell opens: its open/closing/closed phase,
 * the compositor slide, every dismissal path (the bell, an outside or background
 * press, Escape, a route change) and the once-per-selection auto-ack. The bell
 * button itself, and the unread badge on it, stay with the bell in `topbar/shellHeader.tsx`.
 */
export function useNotificationSheet(inboxMode = false, inboxItems: readonly InboxItem[] = []) {
  const location = useLocation()
  const dispatch = useAppDispatch()
  const items = useShownNotes()
  const isMobile = useIsMobile()
  /**
   * ONE phase value, not an `open` + `closing` pair (mirrors the shell's mobile nav
   * drawer in `shell/nav/navRail.tsx`, its phase in `shell/appShell.tsx`, and ChatPage's sessions drawer).
   *
   * The pair was the defect: dismissal set `closing = true` AND `open = false`
   * in the same commit, while the sheet stayed on screen for the whole exit
   * animation. For those 240ms the logical state said closed and the pixels said
   * open, so the bell's `if (open) close() else open()` toggle read a tap as
   * "it's closed, open it" and re-entered the sheet — the reported "tapped to
   * dismiss and it opened again". A phase cannot disagree with itself: anything
   * other than `closed` means the sheet is on screen.
   */
  /** Smart notification: the inbox item whose detail card is open, by its id. The
   *  card sits in the detail panel's slot, so it shares its Escape step. With the
   *  setting off the sheet shows the feed, so no card is open. */
  const [openCardId, setInboxOpenId] = useState<string | null>(null)
  const inboxOpenId = inboxMode ? openCardId : null
  const [phase, setPhase] = useState<'closed' | 'open' | 'closing'>('closed')
  // Read by the handlers, which must see the phase this tap produced rather than
  // the one their closure was rendered with.
  const phaseRef = useRef(phase)
  phaseRef.current = phase
  const open = phase === 'open'
  const closing = phase === 'closing'
  const [selectedTs, setSelectedTs] = useState<string | null>(null)
  // The inbox's counterpart of a selection: the note a banner tap opened the
  // sheet on, whose row the inbox opens. Never a selection, so never an ack.
  const [revealTs, setRevealTs] = useState<string | null>(null)
  const containerRef = useRef<HTMLDivElement>(null)
  const popoverRef = useRef<HTMLDivElement>(null)
  const bellRef = useRef<HTMLButtonElement>(null)
  const sheetRef = useRef<HTMLDivElement | null>(null)
  /** Sheet offset in px: 0 at rest, +parked offscreen to the right. */
  const sheetX = useMotionValue(0)
  /**
   * Where the sheet sits when parked offscreen.
   *
   * Measured off the mounted sheet when there is one. Before the first mount
   * there is nothing to measure, so it is derived from the same rule the layout
   * uses. On mobile that overshoots by the safe-area insets (0 in portrait), and
   * overshooting is invisible — the sheet is offscreen either way and the settle
   * still lands exactly on 0. Deriving it from `innerWidth` on DESKTOP would
   * not be: the sheet is 400px there, so it would enter from far beyond its own
   * edge and the 420ms would be spent crossing empty space.
   */
  const parkedOffset = useCallback(() => {
    const measured = sheetRef.current?.offsetWidth
    if (measured && measured > 0) return measured + NC_SHEET_CLEARANCE
    const w = isMobile ? (typeof window !== 'undefined' ? window.innerWidth : 0) : NC_SHEET_DESKTOP_W
    return w + NC_SHEET_CLEARANCE
  }, [isMobile])
  /**
   * Point the settle at the real sheet so it runs on the COMPOSITOR, and — the
   * reason this replaced the CSS keyframe pair — so a REVERSAL is continuous.
   *
   * `animate-nc-slide-in` / `animate-nc-slide-out` each began at a hardcoded
   * endpoint, so swapping the class mid-flight teleported the sheet to the new
   * animation's `from` instead of continuing from where it was. Measured on a
   * 390px sheet: dismissing 100ms into the entrance jumped it the remaining
   * ~100px to fully-open before sliding out (~325px at 30ms), and re-opening
   * 50ms into the exit flung it the full 410px offscreen and replayed the entire
   * 420ms entrance. `animateDrawer` keyframes from the offset the outgoing
   * animation is PRESENTING, which is exactly the discontinuity those two
   * measurements are.
   *
   * `scrim: null` because the sheet's column scrim is its own CHILD and travels
   * with it; there is no separate backdrop to fade in lockstep. Safe against
   * registerDrawerTargets' projection precondition because nothing rendered
   * INSIDE the sheet uses framer-motion (`NotificationBanner` does, but it is
   * portalled beside the sheet, never within it).
   */
  useEffect(() => registerDrawerTargets(sheetX, {
    panel: () => sheetRef.current,
    scrim: () => null,
    travel: parkedOffset,
  }), [sheetX, parkedOffset])
  const selected = selectedTs ? items.find(n => n.ts === selectedTs) || null : null

  // A detail that closes while it holds focus (its Close button, Escape, an
  // Approve or Reject that removes the note) returns focus to the row that
  // opened it, else the first row, else the bell, not to <body> behind the
  // open sheet.
  const shownTs = selected ? selected.ts : null
  const liveTs = useMemo(() => items.map(n => n.ts), [items])
  useFeedFocusOnDetailClose(
    shownTs,
    liveTs,
    popoverRef,
    () => bellRef.current,
    () => phaseRef.current === 'open',
  )

  // Single dismissal path: every close (bell toggle, outside click, Escape,
  // navigation, error fallback) goes through here so the sheet always gets its
  // slide-out instead of being torn down instantly. Re-entrant by design — a
  // second dismissal while one is already running must not restart the settle.
  const closePanel = useCallback(() => {
    if (phaseRef.current !== 'open') return
    phaseRef.current = 'closing'
    setPhase('closing')
    setSelectedTs(null)
    setRevealTs(null)
    setInboxOpenId(null)
    takeOverDrawer(sheetX)
    animateDrawer(sheetX, parkedOffset(), () => {
      phaseRef.current = 'closed'
      setPhase('closed')
    })
  }, [sheetX, parkedOffset])

  // A Crew switch closes the sheet the way a click outside does (components/overlayRoot).
  useCloseWhenCrewHidden(phase === 'open', closePanel)

  const openPanel = useCallback(() => {
    if (phaseRef.current === 'open') return
    // Seat the parked offset BEFORE the phase flips: the render below serializes
    // `sheetX.get()` into the sheet's inline transform, so writing the value
    // first is what makes the FIRST painted frame offscreen instead of a flash
    // at rest followed by an entrance from nowhere.
    if (phaseRef.current === 'closed') sheetX.set(parkedOffset())
    phaseRef.current = 'open'
    setPhase('open')
    setSelectedTs(null)
    setRevealTs(null)
    setInboxOpenId(null)
    takeOverDrawer(sheetX)
    animateDrawer(sheetX, 0)
    recordEvent('notifications_open', { source: 'topbar' })
  }, [sheetX, parkedOffset])

  // The banner's "open on this note" path: the same open as the bell, then
  // the selection — one state owner, so the popover's auto-ack effect and its
  // detail panel work for a banner tap exactly as for a row tap.
  //
  // The banner stays on screen over a remote Crew, but this sheet belongs to the
  // local one and hides with it, so a tap there brings the local Crew forward:
  // opening the sheet out of sight would retire the banner and ack the note.
  const crewHidden = useLocalCrewHidden()
  const [failedOpen, setFailedOpen] = useState(false)
  // A banner tap's inbox row whose card has not opened yet: it covers from the tap until the card opens.
  const [pendingReveal, setPendingReveal] = useState<string | null>(null)
  // A relay tab covers <main> without hiding the local overlay root, so it is read on its own.
  const relayCovered = useAppSelector(s => s.instances?.relayActive != null)
  // Only a remote Crew in front makes the tap an uncover the read waits on; the first-run sign-in hold hides the root too.
  const remoteInFront = useAppSelector(s => localCovered(s))
  const openPanelOn = useCallback((ts: string) => {
    // A detail card that opens over the transcript this uncovers says so before the read rule looks:
    // in the inbox, the revealed row's card, which opens once the inbox has rendered.
    const opensCard = inboxMode ? !!inboxItemForNote(inboxItems, ts) : items.some(n => n.ts === ts)
    if (!failedOpen && (isMobile || opensCard)) setSheetCoversTranscript(true, remoteInFront)
    if (crewHidden || relayCovered) dispatch(setActiveId(null))
    openPanel()
    if (inboxMode) { setRevealTs(ts); setPendingReveal(opensCard ? ts : null) }
    else setSelectedTs(ts)
  }, [openPanel, crewHidden, relayCovered, remoteInFront, dispatch, inboxMode, inboxItems, isMobile, items, failedOpen])
  // Lives with the bell because it reads the bell's notes: a cron run's note is
  // read when the user opens its chat or it arrives while a pane shows that
  // chat (#23564), never behind a remote Crew, while a crew window covers the
  // pane (ChatPaneChrome draws it over the transcript without unmounting it),
  // or while this sheet covers it: its detail card (the feed's, or Smart
  // notification's inbox card) is opaque and spans the page from the gutter to the sheet, and on a phone the sheet itself is the whole
  // width. OPEN only, never while closing: every jump out of the sheet ("Go to
  // chat", a row's link) closes it in the same gesture that opens the chat, and
  // the transcript it uncovers is what the user is looking at. The bell lives
  // in the main document only, where the crew-window cover shows exactly while
  // a target is stored.
  const crewWindowOpen = useCrewWindow() !== null
  const sheetCovers = open && (selected !== null || inboxOpenId !== null || isMobile)
  useAckCronNotesInView({ hidden: crewHidden || crewWindowOpen || sheetCovers })
  // For the read rule the phone sheet covers until its slide-out ends, and the error card that
  // replaces the sheet when it fails covers no transcript.
  useEffect(() => { if (inboxOpenId !== null || !open) setPendingReveal(null) }, [inboxOpenId, open, pendingReveal])
  const revealPending = pendingReveal !== null && !!inboxItemForNote(inboxItems, pendingReveal)
  const transcriptCovered = !failedOpen && ((open && (selected !== null || inboxOpenId !== null || revealPending)) || (isMobile && phase !== 'closed'))
  useEffect(() => { setSheetCoversTranscript(transcriptCovered) }, [transcriptCovered])
  useEffect(() => () => setSheetCoversTranscript(false), [])

  // See NC_CLOSE_BACKSTOP_MS: `animateDrawer`'s arrival callback owns the
  // unmount, and this only rescues a phase that never heard back at all.
  useEffect(() => {
    if (phase !== 'closing') return
    const t = window.setTimeout(() => {
      phaseRef.current = 'closed'
      setPhase('closed')
    }, NC_CLOSE_BACKSTOP_MS)
    return () => window.clearTimeout(t)
  }, [phase])

  // While the sheet plays its exit animation it is STILL in the DOM, so it must
  // stop being interactive in every modality — not just the pointer. `inert`
  // removes it from the tab order and the accessibility tree too, which is what
  // keeps a leaving panel from stealing a Tab stop or being announced. React 18
  // has no `inert` prop, so it rides through as a plain string attribute;
  // pointer-events-none stays as the floor for browsers without `inert`.
  const leavingProps = (closing
    ? { inert: '', 'aria-hidden': true }
    : {}) as HTMLAttributes<HTMLDivElement>

  // Close popover when the user goes to another page (e.g. the detail panel's
  // "Go to Chat" buttons, or Back). A REPLACE is a page rewriting its own
  // address, as the start page does when it lands on a session (`/chat` becomes
  // `/chat/<slug>?sid=`), so it leaves the sheet open.
  const navigationType = useNavigationType()
  const lastPathRef = useRef(location.pathname)
  useEffect(() => {
    if (location.pathname !== lastPathRef.current) {
      lastPathRef.current = location.pathname
      if (open && navigationType !== 'REPLACE') closePanel()
    }
  }, [location.pathname, navigationType, open, closePanel])

  useEffect(() => {
    if (!open) return
    // Where the pointer gesture in flight began and ended: on the sheet's own
    // background (inside the popover, on no material — see
    // isSheetBackgroundPress) or not. Set by every pointerdown and pointerup,
    // consumed by the click that completes the same gesture.
    let pressedBackground = false
    let releasedBackground = false
    const onBackground = (target: Node, e: MouseEvent) =>
      // A pointer never targets a text node, so a node inside the popover is
      // an Element.
      (popoverRef.current?.contains(target) ?? false) && isSheetBackgroundPress(target as Element, e)
    const onPointerDown = (e: PointerEvent) => {
      const target = e.target as Node | null
      if (!target) return
      const inButton = containerRef.current?.contains(target) ?? false
      const inPopover = popoverRef.current?.contains(target) ?? false
      pressedBackground = onBackground(target, e)
      releasedBackground = false
      // A menu a card opened is drawn outside the popover and is still the sheet's.
      const inCardMenu = target instanceof Element && !!target.closest('[data-nc-material]')
      if (!inButton && !inPopover && !inCardMenu) {
        closePanel()
      }
    }
    const onPointerUp = (e: PointerEvent) => {
      const target = e.target as Node | null
      releasedBackground = !!target && onBackground(target, e)
    }
    // A press on the sheet's background dismisses too, because on a phone the
    // popover's box is the whole viewport under the top bar and nothing else
    // could. It is dismissed at CLICK, not at pointerdown, and only when the
    // gesture both began AND ended there with nothing selected on the way:
    // - at click the sheet is still hit-testable, so the gesture ends on the
    //   sheet and never reaches the page under the transparent strip.
    //   Dismissing at pointerdown made the leaving sheet pointer-transparent
    //   and the same tap's click landed on whatever sat beneath — a
    //   suggestion chip, a link;
    // - a touch drag that starts in the gap between two cards to scroll the
    //   list produces no click, so scrolling still works;
    // - a drag that crosses a card's edge in EITHER direction (selecting its
    //   text) clicks the common ancestor of its two ends, which is background
    //   — requiring both ends to be background is what keeps that from
    //   dismissing, whichever end was the card;
    // - a drag between two background points sweeps the cards between them
    //   into a selection; the selection is the intent, so a click that left
    //   one is not a dismissal either.
    const onClick = (e: MouseEvent) => {
      const backgroundGesture = pressedBackground && releasedBackground
      pressedBackground = false
      releasedBackground = false
      if (!backgroundGesture) return
      const target = e.target as Node | null
      if (!target || !popoverRef.current?.contains(target)) return
      if (!(window.getSelection()?.isCollapsed ?? true)) return
      if (isSheetBackgroundPress(target as Element, e)) closePanel()
    }
    document.addEventListener('pointerdown', onPointerDown)
    document.addEventListener('pointerup', onPointerUp)
    document.addEventListener('click', onClick)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown)
      document.removeEventListener('pointerup', onPointerUp)
      document.removeEventListener('click', onClick)
    }
  }, [open, closePanel])

  // Escape answers through the Escape stack (issue #25202), ranked with the
  // flyouts as a non-modal sheet: a menu or dialog opened over the sheet closes
  // first, and one press never also reaches a layer under it.
  useEscapeLayer(open, e => {
    if (e.isComposing || escapeFromAnotherDialog(e, popoverRef.current)) return 'yield'
    // An armed Clear control disarms on its own Escape.
    if (e.target instanceof Element && e.target.closest('[data-escape-owner]')) return 'yield'
    if (selectedTs) setSelectedTs(null)
    else if (inboxOpenId) {
      // The card first, then the sheet: focus goes back to the row it showed.
      const id = inboxOpenId
      setInboxOpenId(null)
      focusInboxRow(popoverRef, id)
    }
    // Escape is the keyboard dismissal, so return focus to the trigger.
    // The pointer paths deliberately do NOT do this: at pointerdown the
    // click's own focus move hasn't happened yet, so forcing focus here
    // would steal it from whatever the user just clicked.
    else { closePanel(); bellRef.current?.focus() }
    return 'take'
  }, ESCAPE_PRIORITY.flyout)

  // Auto-mark-read when opening a notification's detail -- ONCE per
  // selection. A rejected ack flips the row back to unread
  // (`ackNotification.rejected`), and re-asking on that flip would loop the
  // request forever; the detail panel's own "Mark read" is the retry.
  const autoAckedTsRef = useRef<string | null>(null)
  useEffect(() => {
    if (!selected) { autoAckedTsRef.current = null; return }
    if (selected.acked || autoAckedTsRef.current === selected.ts) return
    autoAckedTsRef.current = selected.ts
    dispatch(ackNotification(selected.ts))
  }, [selected, dispatch])

  const toggle = () => { if (phaseRef.current === 'closed') openPanel(); else closePanel() }
  return {
    items, isMobile, phase, open, closing, selectedTs, setSelectedTs, selected, revealTs, inboxOpenId, setInboxOpenId,
    containerRef, popoverRef, bellRef, sheetRef, sheetX, leavingProps,
    closePanel, openPanelOn, toggle, setFailedOpen,
  }
}

/** Mounted with the sheet's error card, which covers no transcript: the read rule's cover drops while it shows. */
function CoverRelease({ onFailed }: { onFailed: (failed: boolean) => void }) {
  useEffect(() => { onFailed(true); return () => onFailed(false) }, [onFailed])
  return null
}

/** The sheet, portalled into the owning pane's overlay root, and the
 *  live-arrival banner, portalled to `<body>` so it shows over every Crew. */
export function NotificationSheet({ sheet, inbox = null }: {
  sheet: ReturnType<typeof useNotificationSheet>
  /** The bell's inbox while Smart notification is on; drawn in the feed's place. */
  inbox?: NotificationInboxData | null
}) {
  const navigate = useNavigate()
  // Every in-app jump out of this popover runs inside the gate — the inbox
  // link, and the crash fallback's agent hand-off (through the button's own
  // `gate`): the bell is reachable from every page, including one holding an
  // unsaved draft, and each handler also CLOSES the popover — so asking around
  // the `navigate` alone would leave the user's "keep my draft" answer with
  // the panel shut behind it.
  const leave = useGuardedLeave()
  const explore = useExplorePreview()
  // A failed warm-up is retried by the sheet's own load on opening.
  useEffect(() => whenIdle(() => {
    loadNotificationFeed({ demanded: false }).catch(() => {})
    loadNotificationDetail({ demanded: false }).catch(() => {})
    if (smartNotificationOn()) loadNotificationInbox({ demanded: false }).catch(() => {})
  }, SHEET_WARM_IDLE_TIMEOUT_MS), [])
  const {
    isMobile, phase, open, closing, selectedTs, setSelectedTs, selected, revealTs, inboxOpenId, setInboxOpenId,
    popoverRef, bellRef, sheetRef, sheetX, leavingProps, closePanel, openPanelOn,
  } = sheet
  const inboxLeaves = useInboxLeaves(closePanel)
  // Smart notification's card sits beside the list only where both fit: the
  // sheet's pane, not only the viewport, decides (a narrow split pane on a wide
  // screen gets the phone layout). Before the first measure the pane reads wide,
  // but the first card opens by itself only once the width is measured: a pane
  // that turns out narrow lands on the list.
  const [paneRef, paneWidth] = useContainerWidth<HTMLDivElement>()
  const cardBeside = !isMobile && (paneWidth === null || paneWidth >= INBOX_CARD_BESIDE_MIN_PX)
  const openItem = inbox && inboxOpenId ? inbox.items.find(item => item.id === inboxOpenId) ?? null : null
  const guardRepeatPress = useRepeatPressGuard(openItem?.id ?? null)
  const closeCard = useCallback(() => {
    const id = inboxOpenId
    setInboxOpenId(null)
    // Back to the row the card showed, as Escape does.
    if (id) focusInboxRow(popoverRef, id)
  }, [inboxOpenId, setInboxOpenId, popoverRef])
  // The way to the Notifications page, drawn by both of the sheet's bodies: the
  // feed's footer, and the inbox list's header while Smart notification is on.
  const openInbox = <button
    className="text-[12px] text-accent hover:text-accent-hover bg-transparent border-none cursor-pointer"
    onClick={() => leave(() => { closePanel(); navigate('/notifications') }, '/notifications')}
    {...uiLocation('shell.notifications.open-inbox')}
  >
    {i18nT('app.open_inbox')}
  </button>
  return (
    <>
    {(open || closing) && <OverlayPortal>
      <div
        ref={el => { (popoverRef as MutableRefObject<HTMLDivElement | null>).current = el; paneRef(el) }}
        // A relay Crew pane hides under it (lib/relayCrewPanes.ts).
        data-relay-pane-overlay=""
        // Anchored 48px below the viewport top, which the shell has pushed
        // down by the top inset — top-safe-offset-[48px] adds both.
        //
        // Both branches inset horizontally too, because a landscape iPhone is
        // ~852px wide and so takes the NON-mobile branch (isMobile is
        // max-width:767px) — that is where the sensor housing sits beside the
        // sheet's right edge. left-safe-or-3 keeps the desktop 12px gutter
        // and widens to the inset only when there is one.
        className={`fixed z-[60] pointer-events-none top-safe-offset-[48px] bottom-safe ${isMobile ? 'left-safe right-safe' : 'right-safe left-safe-or-3'}`}
      >
        <ErrorBoundary
          scope="notifications-bell"
          fallback={error => (
            <div {...leavingProps} data-nc-material className={`absolute top-0 right-0 ${closing ? 'pointer-events-none' : 'pointer-events-auto'} ${isMobile ? 'w-full' : 'w-[400px]'} glass-surface glass-static rounded-xl shadow-xl flex flex-col items-center justify-center gap-2 p-6 text-center`} style={{ maxHeight: 240 }}>
              <AlertTriangle size={20} className="text-warn" />
              <CoverRelease onFailed={sheet.setFailedOpen} />
              <div className="text-[13px] font-semibold text-text-strong">{i18nT('app.notifications_failed_to_load')}</div>
              {/* The same hand-off as the boundary's default card this panel
                  replaces. The crash's own message is what lets the button
                  recover the journaled report at click time — `|| name` is
                  the value the boundary journals for a message-less throw,
                  and the button renders nothing for an empty string. SOFT,
                  through the same gate as the inbox link below: the crash is
                  contained to the sheet, so the router and store under it
                  are sound, and a full load would rebuild the store and drop
                  every draft it holds — a Remote Crew form under edit lives
                  in `instances.crewForms` precisely so an in-app navigation
                  keeps it, and `beforeunload` never sees a store-held draft.
                  The gate is the button's own, so a veto stages nothing.
                  `onHandoff` dismisses the sheet: a jump to another page
                  closes it through the route change, but a hand-off raised
                  ON the chat changes no route and would leave this panel
                  sitting over the composer it just filled. */}
              <AskAgentButton
                message={error.message || error.name}
                variant="solid"
                gate={proceed => leave(proceed, '/chat')}
                onHandoff={closePanel}
              />
              <button className="text-[12px] text-accent hover:text-accent-hover bg-transparent border-none cursor-pointer" onClick={() => leave(() => { closePanel(); navigate('/notifications') }, '/notifications')}>{i18nT('app.open_the_full_inbox')}</button>
            </div>
          )}
        >
        {/* Sheet — macOS Notification Center style: the panel itself is fully
            transparent (a tinted/blurred panel paints a hard edge at its left
            boundary — exactly what NC doesn't have). Every readable element
            (header, controls, notification rows) is its own floating
            material card instead.
            Invariant: everything composed into the sheet is material (a
            `notif-material` card, a `data-notif-row`, `data-nc-material`, a
            control) or background BY DECISION — an unmarked child dismisses
            the sheet on press (`isSheetBackgroundPress`); the structural test
            in App.notificationSheetBackgroundDismiss.test.tsx enforces it. */}
        <div
          ref={sheetRef}
          {...leavingProps}
          data-nc-phase={phase}
          className={`absolute top-0 bottom-0 right-0 ${closing ? 'pointer-events-none' : 'pointer-events-auto'} ${isMobile ? 'w-full' : 'w-[400px]'} flex flex-col isolate`}
          // Serialized from the MotionValue rather than bound through framer:
          // this element is not framer-bound, and `animateDrawer` writes the
          // arrival into the element's own inline style for exactly that
          // reason. A re-render mid-settle re-serializes a stale offset here,
          // which is harmless — a running animation on `transform` wins over
          // the inline style, and the settle publishes the final value itself.
          style={{ transform: `translate3d(${sheetX.get()}px, 0, 0)` }}
        >
          {/* Column scrim — macOS NC dims/blurs only the strip behind the
              cards and it travels WITH the sheet. The layer extends 80px
              past the sheet's left edge and a mask fades both the dim and
              the blur to nothing there, so there is no hard boundary.
              -z-10 + isolate on the sheet keeps it behind the cards without
              forming a backdrop root (isolation is not a root trigger, so
              the cards' own backdrop-blur still samples the page).
              Strength: 2% black, 2px blur. The 12% / 4px it wore before the
              rows became liquid glass (#3029, for text contrast on flat
              cards) now stacks under every row's own glass tint and
              `glass-shadow`, and read as a heavy shadow down the sheet's
              left edge (measured 248 -> 217 on a white page, 12% darker).
              At 2% the strip still separates the column from the page
              (248 -> 243) without reading as a shadow; the rows carry the
              contrast themselves now. */}
          <div
            aria-hidden="true"
            className="absolute inset-y-0 -left-20 right-0 -z-10 pointer-events-none bg-black/[.02] backdrop-blur-[2px] [mask-image:linear-gradient(to_right,transparent,black_80px)] [-webkit-mask-image:linear-gradient(to_right,transparent,black_80px)]"
          />
          {/* Smart notification's backing. The inbox is short by design (often one
              to three rows), so the see-through column the feed fills with its rows
              would leave most of the page readable through it. The detail card's
              own material backs the column over its whole height, and, with the
              card open beside it, reaches under the card's edge so the gap between
              the two shows no page. It takes presses, so a press on it (the gap
              beside the card included, which lies outside the sheet's own box)
              is a press on the sheet's background: it dismisses at click
              (`isSheetBackgroundPress`) and never reaches the hidden page under it. */}
          {inbox && <div
            aria-hidden="true"
            data-testid="notification-inbox-backing"
            className={`absolute inset-y-0 right-0 ${openItem && cardBeside ? '-left-4' : 'left-0'} -z-10 ${closing ? 'pointer-events-none' : 'pointer-events-auto'} ${INBOX_BACKING_CLASS}`}
          />}
          {/* The inbox card laid over the whole sheet hides the list: it leaves
              the tab order and the accessibility tree until Back. */}
          <div className="flex-1 min-h-0 px-3 py-2 flex flex-col" {...(inbox && openItem && !cardBeside ? { inert: '', 'aria-hidden': true } as HTMLAttributes<HTMLDivElement> : {})}>
            <Suspense fallback={null}>
            {inbox ? <NotificationInbox inbox={inbox} revealTs={revealTs} openId={inboxOpenId} onOpen={setInboxOpenId} autoOpen={cardBeside && paneWidth !== null} openInbox={openInbox} {...inboxLeaves} /> : <NotificationFeed
              variant="mac"
              header={
                <div className="flex items-center px-1 pb-1.5">
                  <span className="text-[14px] font-bold text-text-strong">{i18nT('app.notifications')}</span>
                </div>
              }
              footer={<div className="flex justify-end px-1 pb-1">{openInbox}</div>}
              selectedTs={selectedTs}
              onSelect={n => setSelectedTs(n.ts)}
            />}
            </Suspense>
          </div>
        </div>
        {/* Detail panel — overlays feed on mobile, sits beside it on desktop.
            Rendered plainly (no AnimatePresence): an exit animation here races
            the portal teardown when the popover closes and throws removeChild.
            Material, not background: it is an opaque card, so a press on it
            keeps the sheet like a press on a row does. */}
        {/* The feed's detail, only while the feed is drawn: a selection made there
            before Smart notification turned on is not the inbox's card. */}
        {selected && !inbox && (
          // The card's frame waits with its body, so a first open draws no empty card.
          <Suspense fallback={null}>
          <div
            data-nc-material
            className={`absolute top-0 bottom-0 pointer-events-auto ${isMobile ? 'left-0 right-0' : 'left-0 right-[408px]'} bg-card border border-border rounded-xl shadow-xl overflow-hidden`}
          >
            <NotificationDetailPanel
              n={selected}
              onClose={() => setSelectedTs(null)}
              // A jump out of the card closes the sheet even when the
              // pathname stays /chat (#23564).
              onLeave={closePanel}
            />
          </div>
          </Suspense>
        )}
        {/* Smart notification's detail card, in the same slot and frame: beside the
            list where both fit, else over the whole sheet with a way back. Keyed
            on the item, so the next item's card opens at its top, never at the
            scroll offset the last one was left at. */}
        {inbox && openItem && (
          <Suspense fallback={null}>
          <div
            data-nc-material
            data-testid="notification-inbox-card-slot"
            onClickCapture={guardRepeatPress}
            className={`absolute top-0 bottom-0 pointer-events-auto ${cardBeside ? 'left-0 right-[408px]' : 'left-0 right-0'} bg-card border border-border rounded-xl shadow-xl overflow-hidden`}
          >
            <NotificationInboxCard key={inbox.keys.get(openItem.id) ?? openItem.id} item={openItem} inbox={inbox} onBack={cardBeside ? undefined : closeCard} onClose={cardBeside ? closeCard : undefined} {...inboxLeaves} />
          </div>
          </Suspense>
        )}
        </ErrorBoundary>
      </div>
    </OverlayPortal>}
    {/* Live-arrival banner. Portalled so a transformed ancestor in the top
        bar cannot capture its `fixed` positioning; it borrows the bell for its
        exit vector and this component's open/select mechanics rather than
        holding any selection of its own. Unlike the sheet it goes to
        document.body, not the overlay root: a notification is worth seeing from
        any Crew. Its subtree still reads the local Crew's context (its actions
        use that to bring the local Crew forward), so a layer added inside it
        would land in the hidden root; wrap one in GlobalOverlayScope. */}
    {/* eslint-disable-next-line no-restricted-syntax */}
    {createPortal(
      <NotificationBanner
        bellRef={bellRef}
        popoverOpen={phase !== 'closed'}
        onOpenNote={openPanelOn}
        after={<><FileMenuResultToast /><HiddenProfilesNotice /><GuideLinkNotice />{explore && <MilestoneNoticeToast />}</>}
      />,
      document.body
    )}
    </>
  )
}
