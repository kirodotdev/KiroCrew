import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from 'react'
import { useSmartNotificationKept } from '../../utils/smartNotification'
import { useLocation, useNavigate } from 'react-router-dom'
import { AnimatePresence, motion, useReducedMotion, type TargetAndTransition } from 'framer-motion'
import { i18nT } from '../../i18n/t'
import { store, useAppDispatch, useAppSelector } from '../../store'
import { ackNotification, noteShown } from '../../store/notificationsSlice'
import { localCovered, setActiveId } from '../../store/instancesSlice'
import { useLocalCrewHidden } from '../overlayRoot'
import { useIsMobile } from '../../hooks/useIsMobile'
import { useGuardedLeave } from '../NavigationLeaveGuard'
import { useOpenNoteLink } from './openNoteLink'
import Clickable from '../Clickable'
import Glass from '../Glass'
import ErrorNotice from '../ErrorNotice'
import { MC_LIVE_NOTIFICATION_EVENT, type McLiveNotificationDetail } from '../../hooks/notificationEvent'
import { hostDndQuietsNote } from '../../hooks/hostDnd'
import { isWindowAway } from '../../hooks/windowAway'
import { getViewedThreadSlot } from '../../lib/viewedThread'
import {
  BANNER_AUTO_HIDE_MS, BANNER_DECK_DEPTH, BANNER_EXPANDED_MAX, MC_BANNER_SETTING_CHANGED_EVENT,
  loadBannerEnabled, shouldBannerNote,
} from '../../hooks/notificationBanner'
import type { Notification } from '../../types'
import { noteActionLabel, notePriority, noteText, safeInternalUrl } from './notifMeta'
import NotificationCard, { CARD_RADIUS, type NotificationCardAction } from './NotificationCard'
import SwipeToDismiss from './SwipeToDismiss'
import { CrewmateRosterError, noteMember } from './CrewmateNoteFace'

/** Where a leaving card travels: the vector from its own top-right corner to
 *  the bell's centre, so with `transform-origin: top right` the card shrinks
 *  INTO the bell rather than merely fading near it. */
export interface ExitDelta { dx: number; dy: number }

export function computeExitDelta(card: DOMRect, bell: DOMRect): ExitDelta {
  return {
    dx: bell.left + bell.width / 2 - card.right,
    dy: bell.top + bell.height / 2 - card.top,
  }
}

/** The exit target for one card. Under reduced motion the relocation is a plain
 *  fade — the note is still in the bell, the continuity is the unread dot that
 *  lights as the card goes — and a card with no measured delta (bell unmounted,
 *  first paint) fades too rather than flying to a guessed point. */
export function exitTarget(delta: ExitDelta | undefined, reduced: boolean): TargetAndTransition {
  // A leaving card overlaps the slot the next card slides into, so it must stop
  // taking the pointer as soon as exit starts. Framer Motion treats this
  // non-animatable value as an instant target update.
  if (reduced || !delta) return { opacity: 0, pointerEvents: 'none', transition: { duration: 0.18 } }
  return {
    x: delta.dx, y: delta.dy, scale: 0.15, opacity: 0, originX: 1, originY: 0,
    pointerEvents: 'none',
    transition: { duration: 0.26, ease: [0.4, 0, 1, 1] },
  }
}

/** Deck geometry per depth behind the top card: offset and scale. Recession
 *  is the shell's own `glass-faded` tint step, never an opacity on this
 *  wrapper: opacity < 1 would make it a backdrop root and void the glass
 *  pane's blur, so page content would print through the shell unblurred. */
const DECK_Y = [0, 4, 8]
const DECK_SCALE = [1, 0.98, 0.96]

type ExitDeltas = Record<string, ExitDelta | undefined>

/**
 * macOS Notification Center-style banner for a LIVE notification: one card
 * under the top bar, right-aligned with the bell, that auto-hides by
 * travelling into the bell (leaving the note unread there) or stays until acted
 * on when critical. Several pending cards stack newest-on-top as a deck the
 * user can expand.
 *
 * Arrival comes from `MC_LIVE_NOTIFICATION_EVENT`, never from the store: the
 * store also fills from the boot snapshot and reconnect replays, which are
 * history, not news. Every other suppression (preference off, silenced or
 * passive note, popover open, on /notifications, the note describes the view
 * already on screen) is `shouldBannerNote`, evaluated at arrival against refs
 * so the listener never re-subscribes.
 *
 * The host (the bell button) lends its `bellRef` for the exit vector and its
 * open-on-note mechanics; the banner owns no selection state of its own.
 */
export default function NotificationBanner({ bellRef, popoverOpen, onOpenNote, after }: {
  bellRef: RefObject<HTMLButtonElement | null>
  /** The bell popover is on screen (open or animating shut). */
  popoverOpen: boolean
  /** Open the bell popover with this note selected (the host acks it). */
  onOpenNote: (ts: string) => void
  /** Host content stacked in flow under the cards, sharing this corner instead of overlapping it. */
  after?: ReactNode
}) {
  const dispatch = useAppDispatch()
  const navigate = useNavigate()
  // A note's link navigates as written; a local chat link selects its session first.
  const openNoteLink = useOpenNoteLink()
  const leave = useGuardedLeave()
  const location = useLocation()
  const isMobile = useIsMobile()
  const reduced = !!useReducedMotion()
  const activeSlot = useAppSelector(s => s.chat.activeSlot)
  const notificationItems = useAppSelector(s => s.notifications.items)

  const [pending, setPending] = useState<Notification[]>([])
  const [expanded, setExpanded] = useState(false)
  const [enabled, setEnabled] = useState(loadBannerEnabled)
  // ts → a failed mark-as-read the card is still showing. Keyed by note so a
  // second card's success never clears the first card's notice.
  const [ackFailed, setAckFailed] = useState<Record<string, true>>({})

  // A covered inbox route (an SSH Crew, a relay tab or the sign-in hold) shows nothing, nor does
  // a sheet sliding shut in a hidden overlay root. A relay tab leaves that root shown: read apart.
  const localHidden = useLocalCrewHidden()
  const relayCovered = useAppSelector(s => s.instances?.relayActive != null)
  const sheetShown = popoverOpen && !localHidden
  // Arrival-time context, read by the event listener through refs so the
  // listener subscribes once and still judges each note against the CURRENT
  // route, popover phase, and preference.
  const ctxRef = useRef({ enabled, popoverOpen: sheetShown, pathname: location.pathname, activeSlot })
  ctxRef.current = { enabled, popoverOpen: sheetShown, pathname: location.pathname, activeSlot }

  const cardEls = useRef(new Map<string, HTMLElement>())
  // Mutated in place right before a removal and handed to AnimatePresence as
  // `custom`, so the exit variant of each leaving card reads the vector that
  // was measured while the card was still on screen.
  const exitDeltas = useRef<ExitDeltas>({})

  // ---- shared auto-hide timer ------------------------------------------------
  const timer = useRef<number | null>(null)
  const deadline = useRef(0)
  const remaining = useRef<number | null>(null)
  const paused = useRef(false)
  // The two independent reasons a card is held open, tracked apart. One boolean
  // cannot say WHICH of them still holds: with a single flag the pointer
  // leaving released a hold the KEYBOARD had taken, so a card the user had
  // tabbed into flew off under their focus, and a blur released the POINTER's
  // hold, hiding a card still under the cursor. `paused` stays the one thing
  // the timer reads; these two say who is asking for it.
  const hovering = useRef(false)
  const focusedWithin = useRef(false)
  // The element the two handler pairs are bound to: what "inside the banner"
  // means when the holds are re-read from the DOM after a removal.
  const stackRef = useRef<HTMLDivElement>(null)
  const pendingRef = useRef(pending)
  pendingRef.current = pending
  // The notes rendered as cards by the last render. A card in `cardEls` but not
  // in here is LEAVING: AnimatePresence keeps it mounted, focus and all, until
  // its exit animation ends.
  const shownRef = useRef<ReadonlySet<string>>(new Set())

  const measureExit = useCallback((tsList: string[]) => {
    const bell = bellRef.current?.getBoundingClientRect()
    for (const ts of tsList) {
      const el = cardEls.current.get(ts)
      exitDeltas.current[ts] = bell && el ? computeExitDelta(el.getBoundingClientRect(), bell) : undefined
    }
  }, [bellRef])

  const clearTimer = useCallback(() => {
    if (timer.current !== null) { window.clearTimeout(timer.current); timer.current = null }
  }, [])

  const removeNotes = useCallback((tsList: string[]) => {
    if (tsList.length === 0) return
    measureExit(tsList)
    const gone = new Set(tsList)
    // Derived from the ref, and written back to it, so two removals in one
    // tick (a click that also opens the popover) compose instead of the
    // second one reading the first one's stale list.
    const next = pendingRef.current.filter(n => !gone.has(n.ts))
    pendingRef.current = next
    setPending(next)
    if (next.length <= 1) setExpanded(false)
  }, [measureExit])

  useEffect(() => {
    const held = new Set(notificationItems.filter(n => n.key).map(n => n.ts))
    removeNotes(
      pendingRef.current.filter(n => n.key && !held.has(n.ts)).map(n => n.ts),
    )
  }, [notificationItems, removeNotes])

  const fireAutoHide = useCallback(() => {
    timer.current = null
    remaining.current = null
    removeNotes(pendingRef.current.filter(n => notePriority(n) !== 'critical').map(n => n.ts))
  }, [removeNotes])

  const armTimer = useCallback((ms: number) => {
    clearTimer()
    deadline.current = Date.now() + ms
    timer.current = window.setTimeout(fireAutoHide, ms)
  }, [clearTimer, fireAutoHide])

  // One timer for every default-priority card, restarted by each arrival.
  const restartAutoHide = useCallback(() => {
    if (paused.current) { remaining.current = BANNER_AUTO_HIDE_MS; return }
    remaining.current = null
    armTimer(BANNER_AUTO_HIDE_MS)
  }, [armTimer])

  /** Apply the holds: pause while either owner wants it, resume only when
   *  BOTH have let go. */
  const syncPaused = useCallback(() => {
    const hold = hovering.current || focusedWithin.current
    if (hold === paused.current) return
    paused.current = hold
    if (hold) {
      if (timer.current !== null) {
        remaining.current = Math.max(0, deadline.current - Date.now())
        clearTimer()
      }
      return
    }
    const hasDefault = pendingRef.current.some(n => notePriority(n) !== 'critical')
    if (hasDefault && remaining.current !== null) {
      armTimer(remaining.current)
      remaining.current = null
    }
  }, [armTimer, clearTimer])

  useEffect(() => clearTimer, [clearTimer])

  /** Whether focus on `node` holds the clock: inside the stack, and not inside
   *  a card that is only still mounted to play its exit. */
  const holdsFocus = useCallback((node: Node | null) => {
    if (!node || !stackRef.current?.contains(node)) return false
    for (const [ts, el] of cardEls.current) {
      if (!shownRef.current.has(ts) && el.contains(node)) return false
    }
    return true
  }, [])

  // Re-derive the holds from the DOM after every change to the deck, because a
  // card's removal destroys the ownership without firing the event that
  // releases it: an unmounted focused element sends no blur, so `blurCapture`
  // never runs and a hold taken on a card the user then dismissed would go on
  // pausing the cards that outlive it.
  //
  // The two owners are re-read differently because they are owned at different
  // levels. FOCUS is owned by an ELEMENT, so the only truthful answer is
  // whether a SURVIVING card holds the active one. "The stack contains it" is
  // not that answer: a card that leaves -- dismissed, or pushed out of view by
  // an arrival -- stays mounted, still focused, through its exit animation, and
  // when it finally unmounts nothing re-runs this effect. So focus inside a
  // leaving card is released here, as it starts to leave, not when it is gone.
  // The POINTER is owned by the CONTAINER, and removing a card inside
  // it does not move the boundary the enter/leave pair is measured at, so a
  // pointer hold stays owned and only a real `pointerleave` releases it -- the
  // one exception being an empty deck, where there is no box left to be over.
  //
  // Runs as an effect, not inside `removeNotes`: the handler fires BEFORE React
  // commits the removal, so `document.activeElement` there is still the button
  // that is about to disappear.
  //
  // Keyed on everything `visible` is derived from, not on `pending` alone:
  // expanding the deck, or crossing the mobile breakpoint, changes what is
  // rendered with no note arriving or leaving, and unmounts controls the user
  // may be focused on -- the "+N" pill and the deck shells both expand it.
  useEffect(() => {
    focusedWithin.current = holdsFocus(document.activeElement)
    if (pendingRef.current.length === 0) hovering.current = false
    syncPaused()
  }, [pending, expanded, isMobile, holdsFocus, syncPaused])

  // ---- arrival -----------------------------------------------------------------
  useEffect(() => {
    const onLive = (e: Event) => {
      const note = (e as CustomEvent<McLiveNotificationDetail>).detail?.note
      // The arrival itself still fires under the hub's Do Not Disturb, for its other listeners.
      if (!note || !note.ts || hostDndQuietsNote(note)) return
      const ctx = ctxRef.current
      const ok = shouldBannerNote(note, {
        ...ctx,
        // The complement of the OS toast's gate (useNativeNotification): the
        // two surfaces split the same line, so a live note lands on exactly one.
        windowFocused: !isWindowAway(),
        // Read at arrival, like focus: the Members page registers its thread
        // only while it is visible and focused.
        viewedThread: getViewedThreadSlot(),
        // Any remote Crew in front, SSH or relay, hides every local view.
        relayCovered: localCovered(store.getState()),
      })
      if (!ok) return
      const next = [note, ...pendingRef.current.filter(n => n.ts !== note.ts)]
      pendingRef.current = next
      setPending(next)
      if (notePriority(note) !== 'critical') restartAutoHide()
    }
    window.addEventListener(MC_LIVE_NOTIFICATION_EVENT, onLive)
    return () => window.removeEventListener(MC_LIVE_NOTIFICATION_EVENT, onLive)
  }, [restartAutoHide])

  // ---- preference, live -------------------------------------------------------
  useEffect(() => {
    const reload = () => setEnabled(loadBannerEnabled())
    const onStorage = (e: StorageEvent) => {
      try { if (e.storageArea && e.storageArea !== localStorage) return } catch { /* locked-down storage */ }
      reload()
    }
    window.addEventListener(MC_BANNER_SETTING_CHANGED_EVENT, reload)
    window.addEventListener('storage', onStorage)
    return () => {
      window.removeEventListener(MC_BANNER_SETTING_CHANGED_EVENT, reload)
      window.removeEventListener('storage', onStorage)
    }
  }, [])

  // ---- surfaces that already show the notes ----------------------------------
  // Opening the bell, landing on the inbox page, or switching the banner off
  // retires every pending card: each is now visible elsewhere (or unwanted).
  const onInbox = !localHidden && !relayCovered && (location.pathname === '/notifications' || location.pathname.startsWith('/notifications/'))
  useEffect(() => {
    if ((sheetShown || onInbox || !enabled) && pendingRef.current.length > 0) {
      clearTimer()
      remaining.current = null
      removeNotes(pendingRef.current.map(n => n.ts))
    }
  }, [sheetShown, onInbox, enabled, clearTimer, removeNotes])

  // Smart notification turned on while cards wait: a card the dashboard no longer
  // lists announces nothing, so it leaves (`shouldBannerNote` reads the same rule).
  const smartOn = useSmartNotificationKept()
  useEffect(() => {
    if (!smartOn) return
    const gone = pendingRef.current.filter(n => !noteShown(n, true)).map(n => n.ts)
    if (gone.length) removeNotes(gone)
  }, [smartOn, removeNotes])

  // ---- Escape dismisses the whole stack ---------------------------------------
  // One press clears every card, so a stack never stands between the user and
  // the page controls under it: dismissing only the top card would let the
  // next one take its place. The notes stay unread in the bell, as a closed card's does.
  // A layout effect, so Escape is armed in the commit that shows the card: a
  // passive effect can run a task later and miss a press made in between.
  useLayoutEffect(() => {
    if (pending.length === 0) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || e.defaultPrevented) return
      removeNotes(pending.map(n => n.ts))
    }
    // Window bubble: it runs after every target and document handler, so a
    // press any of them (or an Escape-stack layer) claimed arrives spent.
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [pending, removeNotes])

  // ---- actions ----------------------------------------------------------------
  // The banner shows over every Crew, but its actions land in the local one (a
  // navigation, the leave-guard prompt), so over a remote Crew each brings the
  // local Crew forward first.
  const crewHidden = localHidden || relayCovered
  const showLocalCrew = useCallback(() => {
    if (crewHidden) dispatch(setActiveId(null))
  }, [crewHidden, dispatch])
  const openNote = useCallback((n: Notification) => {
    removeNotes([n.ts])
    onOpenNote(n.ts)
  }, [removeNotes, onOpenNote])

  // Everything happens INSIDE the leave guard: a user who answers "stay" to
  // the unsaved-draft prompt keeps an unread note and a card still on screen.
  // The ack is awaited before the card goes, so a rejected ack leaves the
  // card in place with a notice instead of a vanished card and a note the
  // server still holds unread.
  const runAction = useCallback((n: Notification, url: string) => {
    showLocalCrew()
    leave(async () => {
      const result = await dispatch(ackNotification(n.ts))
      if (ackNotification.rejected.match(result)) {
        setAckFailed(prev => ({ ...prev, [n.ts]: true }))
        return
      }
      setAckFailed(prev => { const { [n.ts]: _drop, ...rest } = prev; void _drop; return rest })
      removeNotes([n.ts])
      openNoteLink(url)
    }, url)
  }, [dispatch, removeNotes, leave, openNoteLink, showLocalCrew])

  // "+N more in your inbox" goes where the popover's own "Open inbox" goes --
  // the /notifications page -- so the word names one place. Guarded like every
  // other navigation out of a floating surface.
  const openInbox = useCallback(() => {
    showLocalCrew()
    leave(() => {
      removeNotes(pendingRef.current.map(n => n.ts))
      navigate('/notifications')
    }, '/notifications')
  }, [removeNotes, leave, navigate, showLocalCrew])

  const anyCritical = pending.some(n => notePriority(n) === 'critical')
  // Mobile shows the newest card alone: there is no room for a deck, and the
  // bell is one tap away for the rest.
  const visible = isMobile ? pending.slice(0, 1) : expanded ? pending.slice(0, BANNER_EXPANDED_MAX) : pending.slice(0, 1 + BANNER_DECK_DEPTH)
  shownRef.current = new Set(visible.map(n => n.ts))
  const overflow = expanded && !isMobile ? pending.length - visible.length : 0
  const deckHidden = !expanded && !isMobile ? pending.length - 1 : 0
  const moreLabel = i18nT('components.notifications.notificationBanner.show_more_notifications_count', { count: deckHidden })
  // A failed crewmate-roster read is reported once on the banner, on the first
  // full card showing a crewmate's note. Deck shells draw no face, so they
  // never carry it. The bell popover and the inbox, which report it on their
  // own, suppress the banner while they are on screen.
  const rosterReportTs = visible.find((n, idx) => (expanded || isMobile || idx === 0) && noteMember(n))?.ts

  const setCardEl = (ts: string) => (el: HTMLElement | null) => {
    if (el) cardEls.current.set(ts, el); else cardEls.current.delete(ts)
  }

  const enterInitial = reduced ? { opacity: 0 } : { x: 40, opacity: 0 }

  return (
    // The live region exists whether or not a card is showing, so assistive
    // tech has a region to announce INTO when the first card lands. `alert`
    // (assertive) only while a critical card is pending; otherwise `status`.
    <div
      role={anyCritical ? 'alert' : 'status'}
      aria-live={anyCritical ? 'assertive' : 'polite'}
      data-testid="notification-banner-region"
      data-banner-count={pending.length}
      className={`fixed z-[59] pointer-events-none top-safe-offset-[50px] ${isMobile ? 'left-safe-offset-3 right-safe-offset-3' : 'right-safe-offset-3 w-[340px]'}`}
    >
      <div
        ref={stackRef}
        className={`relative pointer-events-auto ${expanded ? 'flex flex-col gap-2' : ''}`}
        onPointerEnter={() => { hovering.current = true; syncPaused() }}
        onPointerLeave={() => { hovering.current = false; syncPaused() }}
        onFocusCapture={e => { focusedWithin.current = holdsFocus(e.target); syncPaused() }}
        onBlurCapture={e => {
          if (e.currentTarget.contains(e.relatedTarget as Node | null)) return
          focusedWithin.current = false
          syncPaused()
        }}
      >
        {/* `popLayout` takes a leaving card out of flow the instant it is
            dismissed, so the card behind it moves into its slot straight away
            instead of after the exit finishes. Every card's close sits at the
            same offset from the card's top-right corner, so the next close
            lands under the pointer and repeated clicks clear the stack, the
            way closing iOS notifications or Chrome tabs does. */}
        <AnimatePresence custom={exitDeltas.current} initial={false} mode="popLayout">
          {visible.map((n, idx) => {
            const prio = notePriority(n)
            const deck = !expanded && !isMobile && idx > 0
            const urlActions = (Array.isArray(n.actions) ? n.actions : [])
              .filter(a => typeof a?.id === 'string' && typeof a?.label === 'string' && typeof a?.url === 'string')
              .map(a => ({ ...a, label: noteActionLabel(n, a), safeUrl: safeInternalUrl(a.url) }))
              .filter(a => a.safeUrl)
              .slice(0, 2)
            const isApproval = n.kind === 'approval' && !n.acked
            // At most two quiet capsules; the last (primary) one accent-tinted.
            // An approval offers a single "Review" that opens the bell on the
            // note rather than inventing an approval path of its own.
            const actions: NotificationCardAction[] = isApproval
              ? [{ id: 'review', label: i18nT('components.notifications.notificationBanner.review_action'), tone: 'accent', onClick: () => openNote(n) }]
              : urlActions.map((a, i) => ({
                id: a.id, label: a.label, tone: i === urlActions.length - 1 ? 'accent' : 'text',
                onClick: () => runAction(n, a.safeUrl!),
              }))
            const variants = {
              exit: (custom: ExitDeltas | undefined) => exitTarget(custom?.[n.ts], reduced),
            }
            return (
              <motion.div
                key={n.ts}
                ref={setCardEl(n.ts)}
                layout={!reduced}
                initial={enterInitial}
                animate={reduced
                  ? { opacity: 1, pointerEvents: 'auto' }
                  // Deck cards shrink about the top centre so both side edges
                  // recede evenly; the exit re-anchors to the top-right corner
                  // the travel vector was measured from.
                  : { x: 0, y: deck ? DECK_Y[idx] : 0, scale: deck ? DECK_SCALE[idx] : 1, opacity: 1, originX: deck ? 0.5 : 1, originY: 0, pointerEvents: 'auto' }}
                variants={variants}
                exit="exit"
                transition={{
                  duration: 0.22, ease: 'easeOut',
                  // The slide into a dismissed card's slot is the one motion a
                  // user chases with a second click, so it is short and
                  // front-loaded (ease-out-expo): the next close is under the
                  // pointer within a few frames instead of at the end.
                  layout: { duration: 0.16, ease: [0.16, 1, 0.3, 1] },
                }}
                // A deck card is pinned to the top card's box (inset 0 on the
                // relative stack), so the blank shell always matches its height.
                // The top card is `relative` so its zIndex applies: unpositioned,
                // it painted UNDER the absolute shells, which blurred it and
                // took its close click (the click expanded the deck instead).
                style={{ zIndex: 10 - idx, ...(deck ? { position: 'absolute', left: 0, right: 0, top: 0, bottom: 0 } : { position: 'relative' }) }}
                data-testid="notification-banner-card"
                // A relay Crew pane hides under a critical card (lib/relayCrewPanes.ts).
                // Any other card is a passing note: hiding the whole Crew for it
                // blanked the page each time one came up, and the bell keeps it.
                data-relay-pane-overlay={prio === 'critical' ? '' : undefined}
                data-priority={prio}
                data-deck={deck ? 'true' : undefined}
                className="rounded-2xl"
              >
                {deck ? (
                  // A peeking deck card is a BLANK shell -- the card's glass
                  // and nothing else, as in the chosen mockup -- so no text,
                  // icon or time can print through the translucent top card.
                  // It is one control: "show me the rest".
                  <Glass
                    as="button"
                    type="button"
                    variant="panel"
                    radius={CARD_RADIUS}
                    aria-label={moreLabel}
                    data-testid="notification-banner-deck-shell"
                    className="notif-material glass-shadow glass-faded block w-full h-full cursor-pointer"
                    onClick={() => setExpanded(true)}
                  />
                ) : (
                  // On a phone the card also goes with a horizontal swipe,
                  // through the SAME removal the X performs, so a swiped note
                  // waits in the bell exactly as a closed one does. The X stays
                  // visible there for keyboard and screen-reader users.
                  <SwipeToDismiss enabled={isMobile} reduced={reduced} onDismiss={() => removeNotes([n.ts])}>
                    <NotificationCard
                      n={n}
                      onOpen={() => openNote(n)}
                      openLabel={i18nT('components.notifications.notificationBanner.open_notification', { title: noteText(n).title })}
                      onDismiss={() => removeNotes([n.ts])}
                      dismissLabel={i18nT('components.notifications.notificationBanner.dismiss_notification')}
                      dismissTestId="notification-banner-dismiss"
                      dismissVisible={isMobile}
                      actions={actions}
                      actionsAlign="end"
                      footer={ackFailed[n.ts] || n.ts === rosterReportTs ? (
                        <>
                          {ackFailed[n.ts] && (
                            /* No hand-off: this card floats over whatever page the
                               user is on, which may hold an unsaved draft (a chat
                               composer, a settings form) that the hand-off's
                               navigation to the chat would destroy. The action
                               button on the card is the retry. */
                            <ErrorNotice
                              variant="inline"
                              testId="notification-banner-ack-failed"
                              message={i18nT('components.notifications.notificationBanner.mark_read_failed')}
                              onDismiss={() => setAckFailed(prev => { const { [n.ts]: _drop, ...rest } = prev; void _drop; return rest })}
                            />
                          )}
                          {n.ts === rosterReportTs && <CrewmateRosterError />}
                        </>
                      ) : null}
                    />
                  </SwipeToDismiss>
                )}
              </motion.div>
            )
          })}
        </AnimatePresence>
        {overflow > 0 && (
          <Glass
            as="button"
            type="button"
            variant="chip"
            radius={12}
            className="notif-material glass-shadow glass-hover px-3 py-1.5 text-[12px] text-accent text-center cursor-pointer font-body"
            onClick={openInbox}
          >{i18nT('components.notifications.notificationBanner.more_in_inbox_count', { count: overflow })}</Glass>
        )}
        {deckHidden > 0 && (
          // The deck's peeking edges are a few pixels tall, so the "N more"
          // pill on the top card's corner is the deck's discoverable,
          // finger-sized expand control, and the only trace of cards deeper
          // than the deck can show.
          <Clickable
            aria-label={moreLabel}
            data-testid="notification-banner-count"
            className="absolute -top-2 -left-1.5 z-20 h-[18px] px-2 rounded-full bg-accent text-accent-fg text-[10px] font-semibold flex items-center justify-center shadow-sm cursor-pointer whitespace-nowrap"
            onClick={() => setExpanded(true)}
          >{i18nT('components.notifications.notificationBanner.more_count', { count: deckHidden })}</Clickable>
        )}
      </div>
      {after}
    </div>
  )
}
