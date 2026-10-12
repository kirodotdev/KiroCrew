// Follow / pin / reader-intent policy for the chat virtualizer.
//
// FOLLOW / STICK-TO-BOTTOM
// ========================
// A single `stickRef` boolean is the source of truth for "keep the viewport
// pinned to the bottom". The decision logic lives in FollowController as pure
// functions and is race-proof against the ResizeObserver-vs-scroll-event
// ordering — see that module's header for the rationale. This module owns the
// state those decisions read and write, and every code path that MOVES the
// scroller on follow's behalf:
//   - automatic pins (the resize observer, the append layout effect, the
//     pre-paint re-pin of a height commit) → `pinAuto()` / `prePaintRepin()`
//   - explicit pins and navigation (slot entry, scrollToBottom,
//     scrollToIndex) → `forcePin()` and the imperative API
//
// INVARIANT — every programmatic `scrollTop` write MUST record itself in
// `lastWriteTopRef`, which is why `writeScrollTop` below is the only place a
// raw write is allowed. Read this before adding any code that moves the
// scroller.
//
// The stick-release guard distinguishes "the user scrolled" from "we scrolled"
// by comparing live `scrollTop` against the value we last wrote. An unrecorded
// write therefore looks exactly like user input and releases follow. The guard
// is reliable only because pins are instant, so there is no in-flight animation
// to desynchronise the reference. That makes the invariant load-bearing rather
// than hygienic: the anchor-compensation write has to honour it too, and so must
// any future one.

import { useCallback, useLayoutEffect, useRef, type MutableRefObject, type RefObject } from 'react'
import { attachUserScrollIntent, type ScrollIntentDirection } from '../../utils/searchScroll'
import {
  SCROLL_SETTLE_MS,
  SELF_SCROLL_EPSILON,
  atBottomEpsilon,
  bottomTarget,
  distanceFromBottom,
  evaluateAutoPin,
  followAnchorMode,
  followTarget,
  isEngineClampBelowWrite,
  isSelfScroll,
  pinSuppressedNow,
  resolveUserScrollStick,
  scrollerCollapsed,
  scrollIntentPending,
  type FollowEdge,
  type ScrollGeom,
} from './FollowController'
import {
  bottomPinWindow,
  computeJumpWindow,
  getOffset as getOffsetFn,
  headPinWindow,
  liveWindow,
  tailWindow,
  type HeightGetter,
  type WindowRange,
} from './WindowCalculator'
import type { ScrollToIndexOptions } from './types'
import type { ReadingPositionEntry } from './readingPosition'
import type { ResizeBatch } from './measurement'
import { devLog, inspectorOn } from '../../dev/scrollInspector'
import { releaseReadingPosition } from '../../utils/panelSlide'

/** How a programmatic write must be accounted for by the follow guard. */
export type WriteScrollTop = (
  el: HTMLDivElement,
  top: number,
  behavior: ScrollBehavior,
  accounting: 'pin' | 'release',
  who?: string,
) => void

type Ref<V> = MutableRefObject<V>
type SetWindowRange = (next: WindowRange | ((prev: WindowRange) => WindowRange)) => void

/** The follow state every other owner reads and, at named sites, writes. */
export interface FollowState {
  /** Which end is the live edge (see UseVirtualChatOptions.followEdge). Fixed
   *  for the hook's lifetime in practice; every owner that moves the reader on
   *  follow's behalf reads its target through it. */
  followEdge: FollowEdge
  stickRef: Ref<boolean>
  lastWriteTopRef: Ref<number>
  /** Target of the last programmatic write, whatever its accounting. Only
   *  writeScrollTop sets it, so the follow handler never re-baselines it. */
  lastProgrammaticTopRef: Ref<number>
  lastWriteClientHRef: Ref<number>
  smoothPinActiveRef: Ref<boolean>
  prevSmoothTopRef: Ref<number>
  lastUserScrollAtRef: Ref<number>
  lastHardInputAtRef: Ref<number>
  /** Hard input that named a direction (wheel delta, touch drag, scrolling key).
   *  A tap, a scrollbar grab or a zero-delta wheel names none and moves nothing. */
  lastDirectionalInputAtRef: Ref<number>
  lastUpwardInputAtRef: Ref<number>
  /** DOWNWARD-only sibling of lastUpwardInputAtRef. With the live edge at the
   *  top, a downward input is the one that leaves it, so it is what the held
   *  pin waits on there (see pinAuto). */
  lastDownwardInputAtRef: Ref<number>
  lastGrabInputAtRef: Ref<number>
  lastScrollEventAtRef: Ref<number>
  lastScrollClientHRef: Ref<number>
  lastObservedTopRef: Ref<number>
  viewportGrowthAccumRef: Ref<number>
  readerTravelAccumRef: Ref<number>
  readerIntentAccumRef: Ref<number>
  gestureStartGapRef: Ref<number>
  lastReaderScrollAtRef: Ref<number>
  pinCascadeUntilRef: Ref<number>
  detachSmoothAbort: () => void
  releaseFollowBaseline: (el: HTMLDivElement) => void
  /** The scroller's box lost its height (see restOnShownBox). */
  noteHiddenBox: () => void
  /** The shown box is placed by somebody else, or it shows another chat. */
  forgetHiddenBox: () => void
  /** First look at a box that was hidden: a follower rests on what it shows. */
  restOnShownBox: (el: HTMLDivElement) => void
  /** Ms left on scroll intent that no scroll event has answered yet, else 0. */
  scrollIntentLeft: () => number
  writeScrollTop: WriteScrollTop
  getFollow: () => boolean
  /** Hardware scroll intent (wheel / touch / scrollbar grab / scrolling key).
   *  `px` is the input's own size when it has one (a pixel wheel delta, a
   *  finger's path); `el` is the scroller, for the re-engage a reader asks for
   *  at the bottom edge where no scroll event can answer them. */
  noteHardInput: (dir?: ScrollIntentDirection, px?: number, el?: HTMLElement | null) => void
}

export function useFollowState(followOutput: boolean, followEdge: FollowEdge = 'bottom'): FollowState {
  // ---- Follow / stick-to-bottom state (see FollowController) ----
  //
  // `stickRef`: should the viewport stay pinned to the bottom. Turned OFF only
  // by a genuine user scroll-up; turned ON only by the user returning to the
  // bottom or an explicit/forced pin (slot entry, scrollToBottom).
  //
  // `lastWriteTopRef`: the scrollTop value we last WROTE programmatically.
  // `-1` means "nothing written this session" (resets the race guard on slot
  // switch). Used to (a) recognise our own scroll events and (b) detect, at
  // pin time, that the user scrolled up since our last write — synchronously,
  // beating the RO-vs-scroll-event race.
  const stickRef = useRef<boolean>(followOutput)
  const lastWriteTopRef = useRef<number>(-1)
  // `lastWriteClientHRef`: the scroller's `clientHeight` at the moment
  // `lastWriteTopRef` was recorded — i.e. the viewport box that value was a
  // bottom FOR. Kept in lockstep with it (`-1` alongside `-1`) so the pin
  // evaluation can tell how much of the current distance-from-bottom is our
  // own viewport shrink rather than the user's move (see evaluateAutoPin's
  // `viewportShrink`).
  const lastWriteClientHRef = useRef<number>(-1)
  // True while a smooth scrollTo animation (from pinAuto) is in flight.
  // During this period, scroll events are NOT treated as user-scrolls — they
  // are intermediate frames of our own programmatic smooth-pin.
  const smoothPinActiveRef = useRef(false)
  // Previous scrollTop during smooth-pin animation. Used to detect genuine
  // user scroll-up (scrollTop decreased) vs normal forward animation progress.
  const prevSmoothTopRef = useRef(0)
  // Detaches the current smooth-glide abort listeners. Held in a ref so the
  // glide can be torn down from wherever it ends: user input, natural arrival
  // at the bottom, a replacing glide, or unmount.
  const smoothAbortDetachRef = useRef<(() => void) | null>(null)
  const detachSmoothAbort = useCallback(() => {
    smoothAbortDetachRef.current?.()
  }, [])
  // Timestamp (performance.now) of the last genuine USER scroll. Used to gate
  // RO-driven follow pins so they don't fire mid-fling — see SCROLL_SETTLE_MS.
  // Starts at -Infinity: "no input yet" must never read as "input just
  // happened" (performance.now() can legitimately be near 0 early in a page's
  // life, and is under fake timers in tests).
  const lastUserScrollAtRef = useRef<number>(Number.NEGATIVE_INFINITY)
  // Hard-input-only sibling of lastUserScrollAtRef (see
  // ANCHOR_SAVE_INTENT_WINDOW_MS): written ONLY by attachUserScrollIntent's
  // hardware events and by the smooth-pin grab interrupts, never by scroll
  // events themselves.
  const lastHardInputAtRef = useRef<number>(Number.NEGATIVE_INFINITY)
  const lastProgrammaticTopRef = useRef<number>(-1)
  const lastDirectionalInputAtRef = useRef<number>(Number.NEGATIVE_INFINITY)
  // UPWARD-only sibling of lastHardInputAtRef: stamped when the input's own
  // direction was up (wheel up / upward key / upward touch drag), or when a
  // smooth-glide grab moved scrollTop backward (confirmed upward by motion).
  // resolveUserScrollStick's clamp branch keys its release on THIS stamp, not
  // the direction-blind one: a wheel-down at the bottom is an ordinary input
  // during streaming, and a content-shrink clamp inside its settle window must
  // keep follow armed rather than releasing the reader who asked for the end.
  const lastUpwardInputAtRef = useRef<number>(Number.NEGATIVE_INFINITY)
  const lastDownwardInputAtRef = useRef<number>(Number.NEGATIVE_INFINITY)
  // A pointer landing on the SCROLLBAR (the intent listener's `grab`): a scroll
  // is about to happen and nothing names its direction until the first drag
  // movement scrolls. Held like an upward input until that scroll event (see
  // pinAuto), because a drag that starts upward looks exactly like the upward
  // sub-frame race -- the reader still on our write, the pin about to land on
  // top of the gesture. NOT stamped for a pointer anywhere else in the
  // scroller: selecting text or clicking a link moves nothing, and holding on
  // every click would turn the transcript's own surface into a follow brake.
  const lastGrabInputAtRef = useRef<number>(Number.NEGATIVE_INFINITY)
  // When the scroller last dispatched a scroll event that moved the reader
  // OFF our last write (outside SELF_SCROLL_EPSILON of it). Compared
  // against the upward and grab stamps above it answers "has the reader's
  // scroll landed yet": a stamp newer than the last such event is intent
  // whose effect on `scrollTop` is still in flight, and `scrollIntentPending`
  // holds the automatic pin off until it lands or expires (see pinAuto). An
  // event inside the epsilon is NOT recorded here: it is either our own pin
  // landing or the first frame of the reader's input, and it cannot say which,
  // so it must not read as the reader's answer (see onFollowScroll).
  // Stamped by the scroll handler before anything else reads it.
  const lastScrollEventAtRef = useRef<number>(Number.NEGATIVE_INFINITY)
  // Whether the reader has LEFT the bottom is answered by position alone --
  // `lastWriteTopRef` against live scrollTop in evaluateAutoPin's resting rule
  // -- never by whether a hardware input has been stamped since our last write.
  // An input stamp cannot tell a wheel-down at the end that moved nothing from
  // a scroll-up that did, and reading every stamp as "the reader left" is how a
  // complete message landing in an idle chat stopped following a reader who was
  // still at the end.
  // Follow was RELEASED by the reader: there is no write of ours they are
  // resting on any more, so drop the self-scroll reference with it. Left in
  // place, it kept pointing at the bottom we last pinned -- and a reader who
  // scrolls back down lands on exactly that pixel, because it is still the
  // maximum scrollTop. That arrival then read as our own scroll, the handler
  // skipped its re-engagement branch, and follow never re-armed: the next turn
  // streamed past a reader who had put themselves at the end to watch it. The
  // coverage watchdog's per-tick forcePin used to paper over this by re-arming
  // follow every 500ms; with that misfire gone the reference has to be honest.
  const releaseFollowBaseline = useCallback((el: HTMLDivElement) => {
    lastWriteTopRef.current = -1
    lastWriteClientHRef.current = -1
    // Follow is off, so the reader owns the position again: hand native scroll
    // anchoring back on (the pin turned it off while it owned the bottom -- see
    // followAnchorMode). writeScrollTop keeps it in step on every write and the
    // scroll handler on every scroll event; this covers the releases that pin
    // evaluation decides outside both -- pinAuto and prePaintRepin dropping
    // `stick` from a resize or a commit, with no write of ours after it and no
    // scroll event guaranteed to follow.
    el.style.overflowAnchor = followAnchorMode(false)
  }, [])
  // Scroller height as of the last SCROLL event. Deliberately not
  // `viewportHeightRef`, which the ResizeObserver updates: the resize and the
  // clamp it causes are two separate events, and if the observer ran first the
  // growth would already be folded away by the time the clamp's scroll event
  // asked about it.
  const lastScrollClientHRef = useRef(0)
  // Viewport growth accumulated across the scroll events of ONE gesture -- the
  // value `resolveUserScrollStick` is told about as `viewportGrowth`.
  //
  // A single event's delta is not enough: Safari animates the toolbar collapse
  // over several frames, and each frame's scroll event carries only that
  // frame's growth. Judged per event, a reader nudging down across the
  // animation was credited only the LAST frame's growth while the earlier
  // frames' growth had already carried the band onto them, so follow re-armed
  // on the final frame of every real collapse. The credit therefore runs for as
  // long as the READER's scroll events keep arriving within SCROLL_SETTLE_MS of
  // each other (a gesture in flight, see lastReaderScrollAtRef) and resets once
  // the reader has rested for a settle window, so growth from a collapse they
  // merely sat through is not credited to a later, separate nudge. Only the
  // reader's events contribute: a pin of ours and the glide of a smooth pin
  // are not their gesture, so the box's change across such an event is dropped
  // rather than carried into the next gesture they make. Signed: a shrink
  // inside the same window (the bar re-showing mid-drag) pays growth back, so
  // the total is how much taller the box is than the one the gesture began in.
  // The resolver clamps a net shrink to zero.
  const viewportGrowthAccumRef = useRef(0)
  // The reader's own DOWNWARD travel across the same gesture -- the value
  // `resolveUserScrollStick` is told about as `readerTravel`, and the other
  // half of its rule-3 split: an arrival inside the re-engage band is the
  // reader's when this is at least the growth above. Only user scroll events
  // count (a pin of ours, the glide of a smooth pin and the engine's clamp are
  // not their hand), only positive deltas count (an upward move releases
  // follow on its own and contributes nothing to a later approach), and it
  // lapses and restarts on the same settle window as the growth, so the two
  // totals always describe the same gesture.
  const readerTravelAccumRef = useRef(0)
  // The reader's own downward INPUT across the same gesture, in px, summed
  // from the intent listeners (a pixel wheel delta, a finger's path) rather
  // than from scroll events. It is the travel the reader ASKED for, where
  // `readerTravelAccumRef` is the travel the engine ANSWERED with -- and the
  // answer is clamped at the scroller's maximum. A viewport growth G lowers
  // that maximum by G, so a reader parked D0 above the bottom can be answered
  // at most D0 - G no matter how far they drag: measured on the answer, a
  // deliberate drag to the end from anywhere under 2G away reads as a nudge
  // (D0 - G < G) and is refused the re-engage, and once flush a further drag
  // raises no scroll event at all, so nothing ever re-asks. The input stream
  // has neither limit. It lapses on the same settle window as its siblings,
  // judged in `noteHardInput` against the reader's last scroll OR input, since
  // an input is what OPENS a gesture and arrives before its scroll event. Only
  // a downward input with a size counts: a key or a grab names no distance,
  // and an UPWARD input zeroes the total -- a reversal is no longer a return.
  const readerIntentAccumRef = useRef(0)
  // How far above the bottom the reader was when the current gesture began
  // (Infinity until a gesture has a first observation). The second half of the
  // re-engage test: a drag whose own input would have reached the bottom with
  // NO growth at all (`intent >= D0`) is the reader returning, whatever the
  // box did meanwhile -- the keyboard closing (~300px) during a 250px drag from
  // 200px up would otherwise refuse them on `250 < 300`, a return main had
  // allowed. Seeded on the first event of a gesture from that event's live
  // distance plus the motion the event itself carried.
  const gestureStartGapRef = useRef(Number.POSITIVE_INFINITY)
  // When the READER's last scroll event landed: the clock the two accumulators
  // above lapse on, and the one the viewport observer (measurement.ts)
  // consults before it re-baselines the scroll-event height. "A gesture in
  // flight" has to mean the reader's hand. A streaming turn pins on every
  // tail-row resize, and each pin fires a scroll event of our own well inside
  // the settle window -- keyed on any scroll event, the window never closed
  // for the whole turn, so a box growth mid-turn (the keyboard closing, a
  // banner leaving) stayed in the growth total and the observer never
  // re-baselined it: a reader who then flicked up and came straight back was
  // refused their own arrival because the stale growth outweighed their
  // travel, and the output streamed past them. Stamped where
  // `lastUserScrollAtRef` is stamped for a scroll event -- a user scroll that
  // is not the engine's layout clamp, and the grab that interrupts a smooth
  // glide -- so our pins, glide frames and clamps extend no gesture. Starts at
  // -Infinity like its siblings: "no gesture yet" must read as lapsed.
  const lastReaderScrollAtRef = useRef<number>(Number.NEGATIVE_INFINITY)
  // scrollTop as of the last observed scroll event (self or user). Gives the
  // user-scroll stick decision its direction: a genuine upward move releases
  // follow even inside the 100px at-bottom band. `-1` = no observation yet.
  const lastObservedTopRef = useRef<number>(-1)
  // Deadline for cascade-extended pin suppression — see pinSuppressedNow.
  const pinCascadeUntilRef = useRef<number>(0)

  // How long scroll intent whose scroll event has not dispatched yet still holds
  // (ms, 0 when there is none): an input that leaves the live edge (upward at
  // the bottom edge, downward at the top edge) or a pointer on the scrollbar.
  const scrollIntentLeft = useCallback((): number => scrollIntentPending(
    performance.now(),
    Math.max(followEdge === 'top' ? lastDownwardInputAtRef.current : lastUpwardInputAtRef.current, lastGrabInputAtRef.current),
    lastScrollEventAtRef.current, SCROLL_SETTLE_MS,
  ), [followEdge])

  // A hidden box (`display: none` around the pane) reads scrollTop 0 and takes
  // no write, and comes back at its old offset. So whatever was recorded while
  // it was hidden is not where the reader rests: judged against it, the old
  // offset reads as the reader's own scroll and releases follow. Whoever judges
  // the shown box first calls this first, and rests a follower on what it
  // shows. That is not always the resize observer: a commit that shows the pane
  // runs its layout effects before any observer.
  //
  // `rested` is the offset a follower rested at when the box was hidden. A reader
  // already scrolling away from the live edge as the box comes back can have
  // moved what it shows, so they are judged from there, and their scroll lets
  // go: up from the bottom edge, down from the top edge. The whole note is null
  // while the box is on screen: left behind, it would take a later scroll up for
  // the first look at a shown box, and keep a reader who has left the end.
  const hiddenBoxRef = useRef<{ rested: number | null } | null>(null)
  const noteHiddenBox = useCallback(() => {
    hiddenBoxRef.current ??= { rested: stickRef.current ? lastWriteTopRef.current : null }
  }, [])
  const forgetHiddenBox = useCallback(() => { hiddenBoxRef.current = null }, [])
  const restOnShownBox = useCallback((el: HTMLDivElement) => {
    const hidden = hiddenBoxRef.current
    if (!hidden || scrollerCollapsed(el)) return
    hiddenBoxRef.current = null
    if (!stickRef.current) return
    const shown = el.scrollTop
    // A follower hidden before its first write rested nowhere (-1, the unset mark).
    const rested = hidden.rested != null && hidden.rested >= 0 ? hidden.rested : shown
    const top = scrollIntentLeft() > 0
      ? (followEdge === 'top' ? Math.min(rested, shown) : Math.max(rested, shown))
      : shown
    lastWriteTopRef.current = top
    lastWriteClientHRef.current = el.clientHeight
    lastObservedTopRef.current = top
  }, [scrollIntentLeft, followEdge])

  // Live follow state for consumers. A stable callback rather than state:
  // `stick` flips inside hot paths (scroll handler, RO callback) where a
  // setState per tick would be waste, and the consumers are effect gates that
  // need the CURRENT value at fire time, not a render-synced snapshot.
  const getFollow = useCallback(() => stickRef.current, [])

  // Hardware-intent stamps, fed by the scroller's persistent intent listeners
  // (see the scroll listener in observers.ts). They only stamp time -- the stick
  // decision itself stays with the scroll handler.
  const noteHardInput = useCallback((dir?: ScrollIntentDirection, px?: number, el?: HTMLElement | null) => {
    const now = performance.now()
    // Does this input continue the gesture in flight, or open a new one? An
    // input arrives BEFORE the scroll event it causes, so the first input of a
    // gesture finds the reader's scroll clock lapsed; the input clock is what
    // keeps a run of inputs together, and the scroll clock what keeps a drag's
    // momentum (scroll events with no further input) attached to it.
    const gestureOpen =
      now - lastReaderScrollAtRef.current <= SCROLL_SETTLE_MS ||
      now - lastHardInputAtRef.current <= SCROLL_SETTLE_MS
    const intent = dir === 'down' && typeof px === 'number' && px > 0 ? px : 0
    // An UPWARD input ends the return: whatever downward intent the gesture
    // had banked is no longer a drag toward the bottom, so the total goes to
    // zero rather than merely standing still. Left standing, a single
    // downward jitter frame inside an upward flick (a phone reports per-frame
    // direction) kept `intent > 0` alive for the whole settle window, and the
    // resolver reads that as "moved down" -- which disables the very clamp
    // guard the upward stamp below arms, so a mid-stream content shrink that
    // clamped the reader flush kept follow armed and the next pin snapped
    // them to the end.
    readerIntentAccumRef.current = dir === 'up' ? 0 : gestureOpen ? readerIntentAccumRef.current + intent : intent
    // A fresh gesture measures its approach from where the reader is now; the
    // first scroll event refines this with the motion it carries. Its growth
    // and travel start from zero too: these accumulators are otherwise only
    // reset by the scroll handler's lapse check, which never runs for a
    // gesture that raises no scroll event (an input at the wall), so without
    // this a wheel notch after a long rest would be judged against the LAST
    // gesture's growth and travel and re-arm follow with no growth in flight.
    if (!gestureOpen) {
      gestureStartGapRef.current = el ? distanceFromBottom(el) : Number.POSITIVE_INFINITY
      viewportGrowthAccumRef.current = 0
      readerTravelAccumRef.current = 0
    }
    lastUserScrollAtRef.current = now
    lastHardInputAtRef.current = now
    // Only a confirmed upward input arms the clamp-release stamp — a
    // directionless grab or a downward input must not disable the clamp
    // guard (see lastUpwardInputAtRef).
    if (dir === 'up') lastUpwardInputAtRef.current = now
    if (dir === 'down') lastDownwardInputAtRef.current = now
    if (dir === 'up' || dir === 'down') lastDirectionalInputAtRef.current = now
    // A scrollbar grab arms its own hold (see lastGrabInputAtRef); it is still
    // directionless for the clamp guard above.
    if (dir === 'grab') lastGrabInputAtRef.current = now
    // TOP EDGE: the same wall, at scrollTop 0. A released reader already at
    // the top who scrolls up raises no scroll event, so the input is the only
    // evidence they asked for the live edge. Nothing but their own move can
    // put a reader at 0 (see resolveUserScrollStick's top rules), so the
    // upward input there is the whole test.
    if (followEdge === 'top') {
      if (dir === 'up' && el && followOutput && !stickRef.current && el.scrollTop <= atBottomEpsilon()) {
        stickRef.current = true
        lastWriteTopRef.current = el.scrollTop
        lastWriteClientHRef.current = el.clientHeight
      }
      return
    }
    // THE RE-ENGAGE THE SCROLL HANDLER CANNOT SEE. A released reader the
    // growth clamped flush is at the scroller's maximum: dragging on raises no
    // scroll event, so `onFollowScroll` never runs again for this gesture and
    // follow stays off until they jump to latest or scroll up and back down.
    // The input keeps arriving, though, and it is the same evidence the
    // handler's bottom branch judges, so ask the same resolver with the same
    // accumulators rather than spell the arrival rule a second time. With no
    // scroll event the position is neutral (`prevScrollTop === scrollTop`);
    // the resolver's bottom branch takes the live downward intent as the move
    // and applies its own arrival test, and away from the bottom its band
    // branch returns `stick` (off) for a neutral position. Re-arm with the
    // baseline the handler would have set for a reader who follows from here.
    if (intent > 0 && el && followOutput && !stickRef.current) {
      const geom = { scrollTop: el.scrollTop, scrollHeight: el.scrollHeight, clientHeight: el.clientHeight }
      const reengage = resolveUserScrollStick({
        stick: false,
        followOutput,
        scrollTop: el.scrollTop,
        prevScrollTop: el.scrollTop,
        geom,
        viewportGrowth: viewportGrowthAccumRef.current,
        readerTravel: readerTravelAccumRef.current,
        readerIntent: readerIntentAccumRef.current,
        gestureStartGap: gestureStartGapRef.current,
        upwardInputWithinSettle: now - lastUpwardInputAtRef.current < SCROLL_SETTLE_MS,
      })
      if (reengage) {
        stickRef.current = true
        lastWriteTopRef.current = el.scrollTop
        lastWriteClientHRef.current = el.clientHeight
      }
    }
  }, [followOutput, followEdge])

  // ---- The single chokepoint for programmatic scroll writes ----
  //
  // Enforces the follow invariant STRUCTURALLY rather than by convention: you
  // cannot move the scroller without stating how the follow guard should account
  // for it, because `accounting` is a required argument.
  //   - 'pin'     — we are pinning; the guard remembers this position, so the
  //                 resulting scroll event is recognised as our own.
  //   - 'release' — we are deliberately leaving the bottom (explicit
  //                 navigation); reset the guard sentinel, follow is off anyway.
  // An unaccounted write is indistinguishable from user input and would release
  // follow spuriously. Making the argument mandatory means a future contributor
  // has to make a choice rather than forget one.
  const writeScrollTop = useCallback(
    (
      el: HTMLDivElement,
      top: number,
      behavior: ScrollBehavior,
      accounting: 'pin' | 'release',
      // Which code path is moving the reader. Diagnostic only -- it changes no
      // behaviour -- but fourteen call sites write this scroller and the log
      // could not tell them apart, so a position that ends up somewhere nobody
      // intended cannot be attributed to the write that put it there.
      who?: string,
    ) => {
      if (inspectorOn()) devLog('WRITE', `${who ?? '?'} ${Math.round(el.scrollTop)}->${Math.round(top)}${behavior === 'smooth' ? ' smooth' : ''}`)
      if (typeof el.scrollTo === 'function') el.scrollTo({ top, behavior })
      else el.scrollTop = top
      // Keep native scroll anchoring in step with who owns the position. While
      // follow is armed the pin owns it and Gecko's anchoring must stand down
      // (it fights a bottom pin -- see followAnchorMode); a compensation write
      // for a scrolled-up reader (`stick` false) leaves anchoring ON, which is
      // the mechanism that case depends on. Read `stickRef` rather than
      // `accounting`: the scrolled-up compensations also pin-account, and keying
      // on accounting would wrongly disable anchoring for the reader who needs
      // it. Every follow path assigns `stickRef` before its write, so the value
      // is current here, and the property set re-asserts before the next reflow
      // that could trigger anchoring.
      el.style.overflowAnchor = followAnchorMode(stickRef.current)
      lastWriteTopRef.current = accounting === 'pin' ? top : -1
      lastProgrammaticTopRef.current = top
      lastWriteClientHRef.current = accounting === 'pin' ? el.clientHeight : -1
      // The direction reference must move WITH our own writes, synchronously.
      // A programmatic scroll's event lands asynchronously (and a fake scroller
      // in tests dispatches none), so leaving the reference to the scroll
      // handler alone would measure the user's next move against a position
      // from BEFORE our pin — an upward scroll right after a pin then reads as
      // downward and fails to release follow.
      lastObservedTopRef.current = top
      // A SMOOTH pin animates toward `top` over many frames, and every
      // intermediate scroll event carries a scrollTop that differs from the
      // recorded target — so the passive listener would read those frames as
      // user input and release follow, and a mid-animation append would then be
      // skipped by auto-pin, landing short of the new bottom. Arm the
      // smooth-pin guard so the listener tolerates the glide (it disarms on
      // arrival, or on a genuine upward move: see the scroll handler).
      //
      // Only the explicit "jump to latest" path is smooth; the streaming pin
      // is instant, so this guard only needs to cover the jump-to-latest glide.
      if (accounting === 'pin' && behavior === 'smooth') {
        smoothPinActiveRef.current = true
        prevSmoothTopRef.current = el.scrollTop
        // ...but the guard must yield to REAL input. Its only other release
        // condition is "scrollTop moved backward", which a wheel cannot satisfy
        // while a fast animation is still driving scrollTop forward — so a user
        // wheeling up mid-glide was ignored and still ended up pinned to the
        // bottom (verified in a real browser). A one-shot input listener
        // disarms the guard and releases follow, matching how the jump/search
        // convergence polls already abort on user input.
        const abort = () => {
          // Stale-invocation guard: if the glide already finished, these
          // listeners are leftovers — detach and do nothing. Without this a
          // completed jump left handlers behind that a later, unrelated wheel
          // would fire, releasing follow while no smooth scroll was active.
          if (!smoothPinActiveRef.current) {
            detachSmoothAbort()
            return
          }
          smoothPinActiveRef.current = false
          stickRef.current = false
          lastUserScrollAtRef.current =
            typeof performance !== 'undefined' ? performance.now() : Date.now()
          lastHardInputAtRef.current = lastUserScrollAtRef.current
          // Releasing `stick` alone is not enough: the browser's NATIVE smooth
          // animation keeps running and would still land at the bottom, so the
          // user's input appears ignored. Re-issuing an instant scroll to the
          // CURRENT position cancels the in-flight animation and freezes where
          // they are. lastWriteTop is reset because we are releasing follow.
          if (typeof el.scrollTo === 'function') el.scrollTo({ top: el.scrollTop, behavior: 'auto' })
          lastWriteTopRef.current = -1
          lastWriteClientHRef.current = -1
          // Follow released: the reader owns the position, so native anchoring
          // comes back on (see followAnchorMode).
          el.style.overflowAnchor = followAnchorMode(false)
          detachSmoothAbort()
        }
        // Replace any previous glide's listeners rather than stacking them:
        // repeated jump-to-latest presses would otherwise accumulate handlers.
        // attachUserScrollIntent is the shared input set, so a scrollbar drag
        // or a keyboard scroll aborts the glide too — wheel/touch alone let the
        // animation override both.
        detachSmoothAbort()
        const detachIntent = attachUserScrollIntent(el, abort)
        smoothAbortDetachRef.current = () => {
          detachIntent()
          smoothAbortDetachRef.current = null
        }
      }
    },
    [detachSmoothAbort],
  )

  return {
    followEdge,
    stickRef,
    lastWriteTopRef,
    lastProgrammaticTopRef,
    lastDirectionalInputAtRef,
    lastWriteClientHRef,
    smoothPinActiveRef,
    prevSmoothTopRef,
    lastUserScrollAtRef,
    lastHardInputAtRef,
    lastUpwardInputAtRef,
    lastDownwardInputAtRef,
    lastGrabInputAtRef,
    lastScrollEventAtRef,
    lastScrollClientHRef,
    lastObservedTopRef,
    viewportGrowthAccumRef,
    readerTravelAccumRef,
    readerIntentAccumRef,
    gestureStartGapRef,
    lastReaderScrollAtRef,
    pinCascadeUntilRef,
    detachSmoothAbort,
    releaseFollowBaseline,
    noteHiddenBox,
    forgetHiddenBox,
    restOnShownBox,
    scrollIntentLeft,
    writeScrollTop,
    getFollow,
    noteHardInput,
  }
}

export interface Pinning {
  pinAuto: () => void
  forcePin: () => void
  scrollToBottom: (behavior?: ScrollBehavior) => void
  scrollToIndex: (index: number, options?: ScrollToIndexOptions) => void
  /** The stick section of the scroll handler: a scroll event's effect on follow. */
  onFollowScroll: (el: HTMLDivElement, geom: ScrollGeom) => void
  /** Drop a pin retry held for in-flight scroll intent. The scroll listener
   *  calls it when it detaches from the scroller, since the intent stamps the
   *  retry waits on come from that listener's own input hooks. */
  cancelHeldPinRetry: () => void
  /** Re-target the bottom before paint when a height commit lands under a followed reader. */
  prePaintRepin: (el: HTMLDivElement) => void
  /** The resize observer's follow decision for one batch of entries. */
  followResizeBatch: (batch: ResizeBatch) => void
}

export function usePinning<T>(ctx: {
  followOutput: boolean
  overscan: number
  scrollerRef: RefObject<HTMLDivElement | null>
  itemsRef: Ref<T[]>
  runActiveRef: Ref<boolean | undefined>
  getH: HeightGetter
  setWindowRange: SetWindowRange
  follow: FollowState
  reading: Pick<ReadingPositionEntry, 'settleGateRef' | 'restoreOwnsPosition'>
}): Pinning {
  const { followOutput, overscan, scrollerRef, itemsRef, runActiveRef, getH, setWindowRange } = ctx
  // Live prices for scrollToBottom without making it depend on `getH`.
  const getHRef = useRef(getH)
  getHRef.current = getH
  const {
    followEdge,
    stickRef,
    lastWriteTopRef,
    lastWriteClientHRef,
    smoothPinActiveRef,
    prevSmoothTopRef,
    lastUserScrollAtRef,
    lastHardInputAtRef,
    lastUpwardInputAtRef,
    lastDownwardInputAtRef,
    lastScrollEventAtRef,
    lastScrollClientHRef,
    lastObservedTopRef,
    viewportGrowthAccumRef,
    readerTravelAccumRef,
    readerIntentAccumRef,
    gestureStartGapRef,
    lastReaderScrollAtRef,
    pinCascadeUntilRef,
    detachSmoothAbort,
    releaseFollowBaseline,
    restOnShownBox,
    scrollIntentLeft,
    writeScrollTop,
  } = ctx.follow
  const { settleGateRef, restoreOwnsPosition } = ctx.reading

  // A pin HELD for in-flight scroll intent (see pinAuto) is not a pin skipped:
  // if the intent never scrolls -- the reader clicked the scrollbar thumb
  // without dragging, wheeled up on a transcript shorter than its viewport --
  // no scroll event ever retires it and nothing else would re-run the pin the
  // append asked for. So the hold schedules one retry for the moment the
  // intent expires; pinAuto then re-evaluates against the position, and the
  // scroll handler has had every chance to release `stick` first. One timer at
  // a time (a burst of appends during one hold retries once). It is cancelled
  // from the scroll listener's teardown (observers.ts) -- the lifecycle that
  // owns the intent stamps it waits on -- so this owner adds no effect of its
  // own (the module's effect sequence is pinned: leading chrome, append pin).
  // `pinAutoRef` lets the timer reach the latest pinAuto without the callback
  // naming itself in its own deps.
  const pinAutoRef = useRef<() => void>(() => {})
  const heldPinRetryRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const scheduleHeldPinRetry = useCallback((delayMs: number) => {
    if (heldPinRetryRef.current !== null) return
    heldPinRetryRef.current = setTimeout(() => {
      heldPinRetryRef.current = null
      pinAutoRef.current()
    }, Math.max(1, delayMs))
  }, [])
  const cancelHeldPinRetry = useCallback(() => {
    if (heldPinRetryRef.current !== null) clearTimeout(heldPinRetryRef.current)
    heldPinRetryRef.current = null
  }, [])

  // ---- Pin helpers (the only code that writes el.scrollTop for follow) ----

  // Automatic pin: called when content changed (RO / append / streaming).
  // DELEGATES the decision to FollowController.evaluateAutoPin — the pure,
  // unit-tested race-proof core. evaluateAutoPin reads the LIVE geometry and
  // (a) never pins when stick is released, (b) releases stick synchronously if
  // the user has scrolled up since our last write (scrollTop < lastWriteTop and
  // still away from the bottom — the distance guard tolerates mid-stream
  // shrink), and (c) otherwise pins to the bottom. Its at-bottom test uses the
  // DPR-aware epsilon, so this and the delegated core share one gate.
  //
  // The pin WRITE is INSTANT (behavior:'auto'), not smooth: a streaming
  // response grows the bottom target every token, and a fresh smooth scroll
  // CANCELS the in-flight one and restarts toward the moving target, so on a
  // tall transcript it chases the bottom and never converges. Smooth is
  // reserved for the explicit "jump to latest" path (scrollToBottom).
  //
  // The synchronous scroll-up release is reliable only with the instant write:
  // there is no animation lag, so scrollTop == lastWriteTop right after each pin.
  const pinAuto = useCallback(() => {
    const el = scrollerRef.current
    if (!el) return
    // An in-flight smooth pin is OUR scroll, and mid-glide `scrollTop` sits
    // below the recorded target while still being meaningfully away from the
    // bottom — which is exactly evaluateAutoPin's user-scroll-up signature. A
    // ResizeObserver tick during the glide (streaming output resizes constantly)
    // therefore released follow and left the rest of the response behind. The
    // scroll handler already exempts in-flight glides; this path did not.
    //
    // Preserve follow and do NOT write: re-issuing a smooth scroll every resize
    // tick would cancel and restart the animation each time. Content appended
    // mid-glide is instead re-targeted the
    // moment the glide lands — the arrival branch of the scroll handler runs
    // pinAuto(), which then snaps instantly to the new bottom.
    if (smoothPinActiveRef.current) return
    // A collapsed box (backgrounded mobile tab, display:none pane) has no
    // reader in it, and its geometry lies -- see scrollerCollapsed. Skip the
    // evaluation entirely; the visibility-return handler (useVisibilityReplacement) re-places once
    // the box has a real height again.
    if (scrollerCollapsed(el)) return
    restOnShownBox(el)
    // Scroll intent whose scroll event has not dispatched yet -- an UPWARD
    // wheel/key/touch, or a pointer that landed on the SCROLLBAR and is about
    // to drag: the reader is still on our last write to the pixel, so
    // evaluateAutoPin's position test would read them as resting, and an
    // append landing in this frame -- the one caller of this function with no
    // settle gate of its own (the growth layout effect in
    // useFollowPlacementPins) -- would pin them to the bottom against the
    // scroll they have just begun. Hold the pin and leave `stick` to the
    // scroll event, which releases it if the reader moved up and re-baselines
    // if they did not; retry once when the intent expires, in case it never
    // scrolls (see scheduleHeldPinRetry). Downward and directionless input is
    // NOT held: a wheel-down at the end, a click on a message, a finger that
    // landed and lifted move nothing and must not stop a reply from being
    // followed (the regression the resting rule fixes). With the live edge at
    // the TOP the input that leaves it is a DOWNWARD one, so that is the
    // direction held there (see scrollIntentLeft).
    const heldFor = scrollIntentLeft()
    if (heldFor > 0) {
      scheduleHeldPinRetry(heldFor)
      return
    }
    const geom = { scrollTop: el.scrollTop, scrollHeight: el.scrollHeight, clientHeight: el.clientHeight }
    // The shrink allowance chases a moving bottom; the top target does not move.
    const viewportShrink =
      followEdge === 'bottom' && lastWriteClientHRef.current >= 0 ? lastWriteClientHRef.current - geom.clientHeight : 0
    const result = evaluateAutoPin({
      stick: stickRef.current,
      geom,
      lastWriteTop: lastWriteTopRef.current,
      // Undefined = the caller gave no run signal, which the predicate reads as
      // "assume live" so an unaware caller keeps its behaviour.
      runActive: runActiveRef.current,
      restoreGate: settleGateRef.current,
      // Chrome mounting below the transcript shrinks this box, often
      // spring-animated across many frames. Measure the scroll-up guard
      // against the box our reference was a bottom for, never the box the
      // animation just applied.
      viewportShrink,
      edge: followEdge,
    })
    const wasStick = stickRef.current
    stickRef.current = result.stick
    if (wasStick && !result.stick) releaseFollowBaseline(el)
    if (result.pin) {
      writeScrollTop(el, result.target, 'auto', 'pin', 'autopin')
    } else if (result.stick) {
      // Still following but already at the bottom (no write needed) — keep the
      // self-scroll reference aligned with the current bottom.
      lastWriteTopRef.current = result.target
      lastWriteClientHRef.current = geom.clientHeight
    }
  }, [
    scrollerRef, writeScrollTop, releaseFollowBaseline, restOnShownBox,
    smoothPinActiveRef, lastWriteClientHRef, stickRef, lastWriteTopRef, runActiveRef, settleGateRef,
    scrollIntentLeft, scheduleHeldPinRetry, followEdge,
  ])
  pinAutoRef.current = pinAuto

  // Forced pin: explicit jump to the live edge (slot entry, scrollToBottom API,
  // jump-to-latest pill). Always lands at the edge and (re-)arms follow.
  const forcePin = useCallback(() => {
    const el = scrollerRef.current
    if (!el) return
    stickRef.current = followOutput
    const target = followTarget({ scrollTop: el.scrollTop, scrollHeight: el.scrollHeight, clientHeight: el.clientHeight }, followEdge)
    writeScrollTop(el, target, 'auto', 'pin', 'forcepin')
  }, [followOutput, followEdge, scrollerRef, writeScrollTop, stickRef])

  // FOLLOWED reader under a height commit: re-target the bottom PRE-PAINT in the
  // same commit that repriced the tree. The height-sync anchor consumer calls
  // this in place of its anchor correction whenever follow is armed; it is the
  // pre-paint half of the one automatic-pin decision pinAuto makes post-paint.
  const prePaintRepin = useCallback((el: HTMLDivElement) => {
    // A collapsed box is no place to re-target a bottom from: its
    // `bottomTarget` is `scrollHeight` itself, and the write would be clamped
    // -- and read as a user scroll -- the moment the box comes back. Same
    // predicate as pinAuto, deliberately (see scrollerCollapsed).
    if (scrollerCollapsed(el)) return
    restOnShownBox(el)
    // Gecko clamps scrollTop at the forced layout this commit's geometry reads
    // trigger and delivers the clamp's scroll event a frame later, after the
    // tail has grown back; adopting the clamped position as the reference here,
    // before any early return, makes that late event a self-scroll (see
    // isEngineClampBelowWrite). The rule chases a clamp to a moving bottom; at
    // the TOP edge the target is 0 and a shrink cannot clamp a reader there.
    if (followEdge === 'bottom' && isEngineClampBelowWrite({
      stick: stickRef.current,
      geom: el,
      lastWriteTop: lastWriteTopRef.current,
      upwardInputWithinSettle: performance.now() - lastUpwardInputAtRef.current < SCROLL_SETTLE_MS,
    })) {
      lastWriteTopRef.current = el.scrollTop
      lastWriteClientHRef.current = el.clientHeight
    }
    // An in-flight smooth pin owns the position, exactly as in pinAuto: its
    // mid-glide scrollTop would read as a scroll-up and release follow, and its
    // arrival re-targets the bottom anyway (kirodotdev/KiroCrew#29818). One at
    // rest on its target has no arrival coming (a glide that never moves fires
    // no scroll event), so it falls through and this re-pin's write disarms it.
    if (smoothPinActiveRef.current && !isSelfScroll(el.scrollTop, lastWriteTopRef.current)) return
    // FOLLOWED reader: re-target the bottom PRE-PAINT in the same commit
    // that repriced the tree. pinAuto also does this, but post-paint --
    // which leaves ONE visible frame when a large reprice lands (idle
    // prefetch pages priced by a whale-skewed estimate, then collapsed
    // to farm-measured truth: the bottom rig recorded the spacer swinging
    // tens of thousands of px and the pinned reader teleporting with the
    // clamp -- the field report's parked-at-bottom self-bounce). Writing
    // here makes the whole reprice invisible to a bottom-pinned reader.
    //
    // SETTLE GATE, same principle as SCROLL_SETTLE_MS on the RO auto-pin:
    // a reader who has just started scrolling UP is still `stick` for the
    // few ms until the scroll handler's rAF evaluates and releases follow.
    // A repricing batch committing inside that gap would force them to the
    // bottom mid-gesture -- reported as "I was reading mid-transcript and it
    // suddenly jumped to the end". Real hardware input within the window
    // means the reader's own decision is in flight and outranks this
    // correction; the post-paint pinAuto still handles the genuinely-parked
    // case a frame later.
    if (pinSuppressedNow(performance.now(), lastHardInputAtRef.current, pinCascadeUntilRef.current, SCROLL_SETTLE_MS)) return
    const geom = { scrollTop: el.scrollTop, scrollHeight: el.scrollHeight, clientHeight: el.clientHeight }
    // A SHRINKING viewport is the composer growing under the reader's own
    // typing. The bottom moves DOWN by the shrink without anyone scrolling, so
    // re-targeting it walks the transcript up a line every few characters —
    // reported as the transcript springing back to the bottom while typing a
    // short way above it. `pinSuppressedNow` cannot catch this: the hardware
    // intent listeners are on the SCROLLER, and a keystroke in the composer
    // never reaches them. Growth (composer collapsing, keyboard closing) still
    // pins: that space is being given back. At the TOP edge the shrink moves
    // nothing (the target is 0), so the guard does not apply.
    if (followEdge === 'bottom' && lastWriteClientHRef.current >= 0 && geom.clientHeight < lastWriteClientHRef.current) return
    // Delegate to the same predicate the post-paint pin uses instead of
    // hand-rolling a second gate here: this branch is the pre-paint half of one
    // decision, and a private copy of it is how the idle rule (`runActive`)
    // came to cover one half and not the other.
    const decision = evaluateAutoPin({
      stick: stickRef.current,
      geom,
      lastWriteTop: lastWriteTopRef.current,
      runActive: runActiveRef.current,
      restoreGate: settleGateRef.current,
      edge: followEdge,
    })
    const wasStick = stickRef.current
    stickRef.current = decision.stick
    if (wasStick && !decision.stick) releaseFollowBaseline(el)
    if (!decision.pin) return
    if (Math.abs(el.scrollTop - decision.target) > 0.5) writeScrollTop(el, decision.target, 'auto', 'pin', 'prepin')
  }, [
    writeScrollTop, releaseFollowBaseline, restOnShownBox, followEdge,
    stickRef, lastHardInputAtRef, pinCascadeUntilRef, lastWriteClientHRef, lastWriteTopRef, runActiveRef, settleGateRef,
    lastUpwardInputAtRef, smoothPinActiveRef,
  ])

  const onFollowScroll = useCallback((el: HTMLDivElement, geom: ScrollGeom) => {
    // The scroll of a reader who moves as the box comes back, before anything else judged it.
    if (scrollIntentLeft() > 0) restOnShownBox(el)
    // A scroll event that moved the reader OFF our last write retires the
    // in-flight upward intent (see lastScrollEventAtRef): from here on the
    // position IS the reader's answer, and the decisions below read it. One
    // that landed INSIDE SELF_SCROLL_EPSILON of the write cannot decide either
    // way, so it leaves the intent pending. The engine answers a wheel notch
    // with an animation whose first frame moves a fraction of a pixel to a
    // couple of pixels, and a slow precision touchpad reports a pixel or two
    // per event: such a frame is indistinguishable from the sub-pixel landing
    // of our own pin, so the handler below rightly leaves `stick` alone -- but
    // read as the reader's ANSWER it also retired the hold, and a row appended
    // in that frame then found a reader "resting on our write" and pinned them
    // to the new bottom with an instant write that cancelled the notch's
    // animation as well, so a reader could not leave the bottom of a streaming
    // turn (kirodotdev/KiroCrew#18421). Left pending, the hold keeps the
    // append's pin off until the notch's next frame lands outside the epsilon
    // and releases follow here, or the intent expires unanswered (a wheel the
    // transcript never answered) and the held pin retries against a reader who
    // is still resting.
    if (!isSelfScroll(geom.scrollTop, lastWriteTopRef.current)) lastScrollEventAtRef.current = performance.now()
    // Self-scroll pin writes and the frames of a smooth glide are excluded
    // from every reader-activity signal below: our own writes are not the
    // reader's travel, and the box's change across one of our events is not
    // part of any gesture of theirs -- only the READER's activity counts
    // toward the re-engage split and keeps a gesture in flight.
    const readerMove = !smoothPinActiveRef.current && !isSelfScroll(geom.scrollTop, lastWriteTopRef.current)
    // A gap longer than the settle window since the READER's last scroll
    // event means they rested, and a fresh gesture starts from zero. Measured
    // from their events alone (see lastReaderScrollAtRef): a streaming turn's
    // pins arrive every few frames and must not keep a gesture open.
    const scrollNow = performance.now()
    const gestureLapsed = scrollNow - lastReaderScrollAtRef.current > SCROLL_SETTLE_MS
    // Fold this event's viewport delta into the gesture's running growth
    // (see viewportGrowthAccumRef). Measured against the height as of the
    // previous SCROLL event, not the ResizeObserver's, because the resize
    // and the clamp it causes are separate events and the observer may run
    // first. Growth that landed WHILE the reader rested is not in that delta:
    // the ResizeObserver's viewport branch (measurement.ts) re-baselines
    // lastScrollClientHRef when the box changes with no reader scroll event
    // in the window, so what is left here is the growth of this gesture's own
    // frames. Only a reader event contributes; across one of our own events
    // the delta is dropped (the baseline still moves below), never carried
    // forward.
    const growthDelta =
      readerMove && lastScrollClientHRef.current > 0 ? geom.clientHeight - lastScrollClientHRef.current : 0
    // A rest longer than the settle window ends the previous gesture, so the
    // total restarts from THIS event's delta rather than adding to a stale
    // one.
    viewportGrowthAccumRef.current = gestureLapsed ? growthDelta : viewportGrowthAccumRef.current + growthDelta
    // The reader's downward travel this gesture (see readerTravelAccumRef).
    // A first event on a fresh scroller has no direction reference, and an
    // engine clamp or an upward move only ever lowers scrollTop, so each of
    // those adds nothing.
    const travelDelta =
      readerMove && lastObservedTopRef.current >= 0 ? Math.max(0, geom.scrollTop - lastObservedTopRef.current) : 0
    readerTravelAccumRef.current = gestureLapsed ? travelDelta : readerTravelAccumRef.current + travelDelta
    if (gestureLapsed) {
      // A gesture the reader's hand opened has its first input stamped within
      // the window (the intent listeners fire before this event) and
      // `noteHardInput` has already started the intent total and the gap for
      // it. Anything else starting a gesture here -- the engine's clamp, iOS
      // momentum outliving the window -- carries no input of theirs, so an
      // intent total left over from an earlier gesture must not be read as
      // this one's.
      if (scrollNow - lastHardInputAtRef.current > SCROLL_SETTLE_MS) {
        readerIntentAccumRef.current = 0
        gestureStartGapRef.current = Number.POSITIVE_INFINITY
      }
      // The gap the gesture set out to close: this event's live distance plus
      // the approach the event itself already made (the reader's travel and
      // the box's growth both shorten it). Overwrites the input-time seed,
      // which could not see this event's motion.
      if (readerMove) gestureStartGapRef.current = distanceFromBottom(geom) + travelDelta + Math.max(0, growthDelta)
    }
    // Only a genuine USER scroll updates stick. Our own programmatic pins
    // fire scroll events too; isSelfScroll filters them out so they never
    // flip stick. (Releasing on user scroll-up also happens synchronously
    // inside pinAuto via the live-scrollTop guard — this handler covers the
    // common case and re-arming when the user returns to the bottom.)
    // During a smooth-pin animation, intermediate scroll events are ours —
    // don't treat them as user scrolls.
    if (smoothPinActiveRef.current) {
      // Arrived: the glide is over, so drop its abort listeners.
      //
      // Arrival is measured against the value we actually WROTE
      // (`lastWriteTopRef`), not `atBottom`. `atBottom` uses the 100px UI
      // threshold, which the glide enters while the native animation still
      // has up to 100px to run; disarming there left the remaining animation
      // un-abortable, so a user grabbing the page inside that band would be
      // scrolled to the bottom anyway. `isSelfScroll` compares against the
      // pin target within SELF_SCROLL_EPSILON, so we disarm only once the
      // animation has genuinely landed. `bottomAnchored` is the fallback for
      // a pin whose target was clamped by the browser (a shrinking
      // scrollHeight can leave scrollTop short of the requested value
      // forever, which would otherwise leak the listeners).
      const bottomAnchored = followEdge === 'top'
        ? geom.scrollTop <= SELF_SCROLL_EPSILON
        : geom.scrollHeight - (geom.scrollTop + geom.clientHeight) <= SELF_SCROLL_EPSILON
      if (isSelfScroll(el.scrollTop, lastWriteTopRef.current) || bottomAnchored) {
        smoothPinActiveRef.current = false
        detachSmoothAbort()
        // Content appended DURING the glide moved the bottom, and pinAuto
        // deliberately declined to re-target mid-animation (restarting a
        // smooth scroll every resize tick stutters). Now that the animation
        // has landed, correct the shortfall instantly.
        pinAuto()
      }
      // If the user grabs the page mid-animation and scrolls AWAY from the
      // edge, scrollTop moves backward against the glide. Normal animation
      // progress always moves it toward the target: up toward 0 for the top
      // edge, down toward the bottom otherwise.
      else if (
        followEdge === 'top'
          ? el.scrollTop > prevSmoothTopRef.current + 1
          : el.scrollTop < prevSmoothTopRef.current - 1
      ) {
        smoothPinActiveRef.current = false
        lastUserScrollAtRef.current = performance.now()
        lastHardInputAtRef.current = lastUserScrollAtRef.current
        // The grab is the reader's hand on the scroller: it opens a gesture.
        lastReaderScrollAtRef.current = lastUserScrollAtRef.current
        // scrollTop moving backward against the animation IS a confirmed
        // gesture away from the edge, so it also arms that direction's stamp.
        if (followEdge === 'top') lastDownwardInputAtRef.current = lastUserScrollAtRef.current
        else lastUpwardInputAtRef.current = lastUserScrollAtRef.current
        stickRef.current = false
        detachSmoothAbort()
      }
      prevSmoothTopRef.current = el.scrollTop
    } else if (!isSelfScroll(el.scrollTop, lastWriteTopRef.current)) {
      // A scroll we did not write that leaves us EXACTLY at the bottom was the
      // layout engine's: the browser clamps scrollTop when a shrinking
      // scrollHeight drops the maximum below it, and a spacer re-estimate does
      // the same.
      //
      // The test is the CLAMP — distance within SELF_SCROLL_EPSILON — and NOT
      // the 100px `atBottom` UI band. resolveUserScrollStick's bottom-epsilon
      // branch is what keeps `stick` armed across the clamp; widening this to
      // the 100px band would erase the only evidence evaluateAutoPin has of a
      // real 3-100px scroll-up. A scrollTop of 0 is never a clamp's doing at
      // the TOP edge (a shrink lowers the maximum, not the minimum), so the
      // absorption below does not apply there.
      const clampedAtBottom =
        followEdge === 'bottom' &&
        geom.scrollHeight - (geom.scrollTop + geom.clientHeight) <= SELF_SCROLL_EPSILON
      const wasStick = stickRef.current
      stickRef.current = resolveUserScrollStick({
        stick: stickRef.current,
        followOutput,
        scrollTop: el.scrollTop,
        prevScrollTop: lastObservedTopRef.current,
        geom,
        // How much viewport came BACK across this gesture's scroll events. A
        // deletion shrinks the composer, this grows, the maximum scrollTop
        // drops, and the engine clamps a near-bottom reader to the end with no
        // write to see. Without this the clamp reads as the reader returning to
        // the bottom and re-arms follow for someone who never touched it.
        // Accumulated rather than per event so a collapse animated over
        // several frames is credited in full (see viewportGrowthAccumRef).
        viewportGrowth: viewportGrowthAccumRef.current,
        // The reader's own downward travel over the same gesture, so an
        // arrival inside the re-engage band is credited to whichever of the
        // two -- the reader or the box's growth -- closed more of the gap
        // (see readerTravelAccumRef).
        readerTravel: readerTravelAccumRef.current,
        // The same travel as the reader ASKED for it, before the engine clamped
        // the answer at the scroller's maximum, and the gap the gesture set out
        // to close (see readerIntentAccumRef / gestureStartGapRef): a drag the
        // growth stopped short is still the reader's when its own size covers
        // the growth or the whole gap.
        readerIntent: readerIntentAccumRef.current,
        gestureStartGap: gestureStartGapRef.current,
        // An UPWARD hardware input stamped within the settle window is proof
        // the reader scrolled up. The intent listeners stamp its direction
        // BEFORE this scroll event dispatches, so a landing at the bottom
        // under a fresh upward stamp is the reader's own scroll-up coinciding
        // with a content shrink, not the engine's clamp — release follow
        // instead of holding the reader at the end. A downward or
        // directionless input leaves the clamp guard in place.
        upwardInputWithinSettle:
          performance.now() - lastUpwardInputAtRef.current < SCROLL_SETTLE_MS,
        edge: followEdge,
      })
      if (wasStick && !stickRef.current) releaseFollowBaseline(el)
      const layoutClamp = stickRef.current && clampedAtBottom
      // A clamp is OUR layout change, so it must not be stamped as input.
      // `lastUserScrollAtRef` arms the SCROLL_SETTLE_MS gate that holds
      // automatic pins off while a gesture is in flight, so stamping it for a
      // clamp spent the whole window on our own reflow. A send that queues
      // behind a busy turn does both halves at once: the queued row regroups
      // the turn and remounts tail rows (content shrinks — the clamp), and the
      // queue band mounts below the transcript and spring-animates the
      // scroller's box smaller over the following frames. Every one of those
      // viewport re-pins was then suppressed, so the transcript sat up to a
      // card-height below the bottom until the gate expired — measured on the
      // real build: the box shrank 617 -> 588 across 130ms with scrollTop
      // frozen, and the first pin landed at 154ms, one frame AFTER the last
      // shrink step. Whether the animation outlived the gate is what made the
      // defect intermittent.
      //
      // Genuine input keeps its own signal: the persistent intent listeners
      // (useScrollListener in observers.ts attaches them; they stamp through
      // noteHardInput) fire at wheel/touch/key/scrollbar time, which is EARLIER than
      // the scroll event this branch handles, so nothing is lost by declining
      // to stamp here. `stick` and `lastWriteTop` already treat the clamp as
      // ours; the gate now agrees with them.
      if (!layoutClamp) lastUserScrollAtRef.current = performance.now()
      // The gesture clock the growth and travel totals lapse on answers a
      // different question -- is the reader's HAND on the scroller? -- and is
      // gated on their input, not on `stick`. `layoutClamp` requires follow to
      // be armed, so a RELEASED reader's own engine clamp (the growth dropping
      // the maximum under someone parked near the bottom, no finger near the
      // screen) fell through it and was stamped as a gesture: the clamp's
      // growth was then charged to their next flick down inside the window,
      // and refused it. A landing flush at the bottom is the reader's only when
      // an input of theirs is in the window; any other flush landing is the
      // engine's whatever `stick` says. Landings anywhere else are theirs as
      // before -- a clamp only ever lands flush.
      const engineClamp = clampedAtBottom && performance.now() - lastHardInputAtRef.current > SCROLL_SETTLE_MS
      if (!engineClamp) lastReaderScrollAtRef.current = performance.now()
      // Re-baseline the self-scroll reference to where this event left a reader
      // whose follow is still armed.
      //
      // For the CLAMP that is where the engine put us — otherwise the reference
      // keeps pointing at our last write, and the next pin evaluation reads that
      // gap as a user scroll-up, releasing follow for the rest of the turn with
      // only a manual scroll back to the bottom able to re-arm it.
      //
      // For the reader's OWN scroll that kept or re-armed follow (a return into
      // FOLLOW_REENGAGE_PX of the bottom, a downward move that stayed
      // following) it is the place they chose to follow FROM. The release that
      // preceded a re-engagement left the reference at -1, and a reference at
      // -1 has nothing for evaluateAutoPin's resting rule to match: a complete
      // message landing while nothing ran then found this reader "off our
      // write" and released them again, so a crewmate's reply arriving in an
      // idle DM stayed below the fold for someone who had just scrolled back
      // down to watch for it. Recording their position makes the next gap that
      // opens under them, with no further scroll of theirs, content's to close.
      if (stickRef.current) {
        lastWriteTopRef.current = el.scrollTop
        lastWriteClientHRef.current = geom.clientHeight
      }
    }
    // Direction reference for the next event — updated for self-scrolls too,
    // so a user move right after our own pin is measured against where the
    // pin actually left the viewport.
    lastObservedTopRef.current = el.scrollTop
    // Native scroll anchoring follows `stick` as this event resolved it (see
    // followAnchorMode): every release decided above -- a reader scroll-up, a
    // grab mid smooth-glide -- hands it back on, and a reader scroll that
    // re-arms follow turns it off before the next tail growth can drag the
    // pin. Set once here, after both branches, so no path out of this handler
    // leaves the mode stale.
    el.style.overflowAnchor = followAnchorMode(stickRef.current)
    lastScrollClientHRef.current = el.clientHeight
  }, [
    followOutput, followEdge, pinAuto, detachSmoothAbort, releaseFollowBaseline, restOnShownBox, scrollIntentLeft,
    smoothPinActiveRef, lastWriteTopRef, prevSmoothTopRef, lastUserScrollAtRef, lastHardInputAtRef,
    lastUpwardInputAtRef, lastDownwardInputAtRef, lastScrollEventAtRef, stickRef, lastObservedTopRef, lastScrollClientHRef, lastWriteClientHRef,
    viewportGrowthAccumRef, readerTravelAccumRef, readerIntentAccumRef, gestureStartGapRef, lastReaderScrollAtRef,
  ])

  const followResizeBatch = useCallback((batch: ResizeBatch) => {
    const { genuineResize, tailRowResized, firstMount, viewportResized, trailingChromeResized } = batch
    // TOP EDGE. Growth anywhere lands at or below a reader at scrollTop 0, so
    // no resize moves their target and the tail-row rules below have nothing
    // to follow. A follower only needs the 0-check (they may sit in the
    // re-engage band, where native anchoring can carry them off 0), under the
    // same settle gate; a released reader is the shift compensation's.
    if (followEdge === 'top') {
      if (!stickRef.current) return
      if (!(genuineResize || firstMount || viewportResized || trailingChromeResized)) return
      const now = performance.now()
      if (pinSuppressedNow(now, lastUserScrollAtRef.current, pinCascadeUntilRef.current, SCROLL_SETTLE_MS)) {
        pinCascadeUntilRef.current = now + SCROLL_SETTLE_MS
        return
      }
      pinAuto()
      return
    }
    // Follow streaming/widget growth — but only while the user is NOT
    // actively scrolling. A widget that re-measures mid-fling must not yank
    // the user to the bottom (which would also unmount the rows they were
    // scrolling through). pinAuto itself is still race-proof for the
    // stationary case.
    //
    // A first-mount normally must NOT pin (it fires during scroll-up window
    // expansion and would yank the user). But while we're actively following
    // (stick armed), a freshly mounted tall row at the bottom is genuinely
    // new content to follow — e.g. a widget rendering inside the streaming
    // message right as the turn re-keys (single → grouped turn) and remounts
    // the row, which otherwise looks like a first-mount and skips the pin.
    // pinAuto still releases if the live geometry shows a real scroll-up.
    // Only TAIL growth is followed. `genuineResize` alone would follow a
    // disclosure the user opened 50 messages up (see tailRowResized). A
    // viewport resize is followed only while FOLLOWING, and only for a shrink
    // (see the viewport branch of measureResizeEntries for the direction argument).
    // Trailing chrome (the host's `belowRows`: the working footer that mounts
    // under a reply gone quiet) is content BELOW the tail, so its growth is
    // followed on the same terms as a tail row's -- while following. A reader
    // who scrolled up keeps their place; the footer is theirs to scroll to.
    const shouldFollow =
      (genuineResize && tailRowResized)
      || ((firstMount || viewportResized || trailingChromeResized) && stickRef.current)
    // The settle gate applies even while following: with `stick` armed the
    // old bypass meant every RO tick pinned instantly DURING an active
    // gesture — the pin write and the user's input fought over scrollTop
    // frame by frame (visible as jitter) until the scroll event finally
    // released `stick`. Intent listeners bump the timestamp at input time,
    // so the gate holds pins off from the first wheel/touch/key/scrollbar
    // event; a stationary reader at the bottom is untouched (no input →
    // timestamp stays old → pins flow).
    if (shouldFollow) {
      const now = performance.now()
      if (pinSuppressedNow(now, lastUserScrollAtRef.current, pinCascadeUntilRef.current, SCROLL_SETTLE_MS)) {
        // This resize belongs to a cascade the user's own input started —
        // hold the gate open past it rather than pinning into its tail.
        pinCascadeUntilRef.current = now + SCROLL_SETTLE_MS
      } else {
        // kirodotdev/KiroCrew#17320. A tail APPEND under a still, followed
        // reader whose scrollTop was displaced DOWN off our last write by our
        // OWN layout — the composer dock shrinking as the run ends drops the
        // scroller's `paddingBottom` reserve, and the engine clamps scrollTop
        // to the smaller max — then grows further when the reply's per-message
        // footer (model/clock/duration, ~108px) renders. evaluateAutoPin's
        // resting rule carries a reader who is on our write to the pixel, but
        // this clamp lands them a few px BELOW it with no scroll event to
        // re-baseline onto (the footer-grow RO beat it), so the reader falls to
        // the idle-release branch and the footer is stranded under the dock.
        //
        // Re-baseline onto the clamped position here, exactly as the scroll
        // handler does for a clamp it DID see ("resting on a re-baselined write
        // counts as resting"), so pinAuto reads the append as content under a
        // resting reader and carries them. Gated hard: a tail APPEND only
        // (`genuineResize && tailRowResized` — never a mid-transcript
        // disclosure), `stick` still armed, and the reader at or BELOW our write
        // (`scrollTop <= lastWriteTop` — a clamp or a content push). A genuine
        // scroll-up lowers scrollTop too, but it stamps `lastUserScrollAtRef`,
        // so pinSuppressedNow above already held it out of this branch. This
        // only re-anchors a reader this branch would otherwise strand; it
        // writes no scroll of its own — pinAuto owns the write.
        const el = scrollerRef.current
        // Never mid-glide: a glide sits below its own write on the way down,
        // and re-baselining there leaves its landing unrecognised.
        if (
          el
          && genuineResize && tailRowResized && stickRef.current
          && !smoothPinActiveRef.current
          && lastWriteTopRef.current >= 0
          && el.scrollTop <= lastWriteTopRef.current
        ) {
          lastWriteTopRef.current = el.scrollTop
          lastWriteClientHRef.current = el.clientHeight
        }
        pinAuto()
      }
    }
  }, [pinAuto, followEdge, stickRef, lastUserScrollAtRef, pinCascadeUntilRef, scrollerRef, lastWriteTopRef, lastWriteClientHRef, smoothPinActiveRef])

  // ---- scrollToIndex / scrollToBottom imperative APIs ----

  const scrollToIndex = useCallback(
    (index: number, options?: ScrollToIndexOptions) => {
      const el = scrollerRef.current
      if (!el) return
      const count = itemsRef.current.length
      if (count === 0) return
      // Explicit navigation owns the position from here (utils/panelSlide).
      releaseReadingPosition(el)
      const t = Math.max(0, Math.min(count - 1, Math.floor(index)))
      setWindowRange(computeJumpWindow(t, count, overscan))
      requestAnimationFrame(() => {
        const off = getOffsetFn(t, count, getH)
        const align = options?.align ?? 'start'
        const behavior = options?.behavior ?? 'auto'
        const itemH = getH(t)
        let scrollTop = off
        if (align === 'center') scrollTop = off - el.clientHeight / 2 + itemH / 2
        else if (align === 'end') scrollTop = off - el.clientHeight + itemH
        scrollTop = Math.max(0, Math.min(el.scrollHeight - el.clientHeight, scrollTop))
        // Jumping to a specific index is an explicit "stop following" intent.
        stickRef.current = false
        writeScrollTop(el, scrollTop, behavior, 'release', 'toIndex')
      })
    },
    [overscan, getH, scrollerRef, writeScrollTop, itemsRef, setWindowRange, stickRef],
  )

  const scrollToBottom = useCallback(
    (behavior: ScrollBehavior = 'auto') => {
      const el = scrollerRef.current
      if (!el) return
      const count = itemsRef.current.length
      if (count === 0) return
      // A restore owns the position: refuse, and do NOT arm follow on the way
      // out. The hazard is not that this pin is wrong when it is decided -- it is
      // that it is decided and APPLIED in different states. The caller's gate
      // (`autoFollowAllowed`) asks "is the reader within a viewport of the
      // bottom", which is true while the previous session's scrollTop is still in
      // place, and the actual write is deferred to the rAF below -- by which time
      // the restore has placed the reader mid-history. Captured on a phone as
      // `RESTORE.OK idx=5 n=40` followed by a burst of `WRITE bottom`, landing a
      // reader who had left 24,600px from the end at `to-end 0px`.
      if (restoreOwnsPosition()) return
      // Explicit navigation owns the position from here (utils/panelSlide).
      releaseReadingPosition(el)
      // Mount the live-edge window so its rows have real heights, then
      // force-pin: the tail for a bottom follower, the head for the top edge.
      // The window covers the viewport (bottomPinWindow, headPinWindow): a bare
      // overscan-sized window unmounted the rows on screen and showed the
      // spacer's placeholder bars for the frames until the pin's scroll
      // remounted them. Prices are read through a ref so this callback keeps
      // its identity across a session or height-scope change (the surface
      // contract).
      setWindowRange(followEdge === 'top'
        ? headPinWindow(count, overscan, getHRef.current, el.clientHeight)
        : bottomPinWindow(count, overscan, getHRef.current, el.clientHeight))
      // Arm follow immediately so a streaming chunk that lands between now and
      // the rAF is also followed.
      stickRef.current = followOutput
      const pinToBottom = (b: ScrollBehavior) => {
        // Re-checked at APPLY time, not only at decision time: the gate can go up
        // in the frame between the two, which is exactly the race above.
        if (restoreOwnsPosition()) return
        const target = followTarget({ scrollTop: el.scrollTop, scrollHeight: el.scrollHeight, clientHeight: el.clientHeight }, followEdge)
        stickRef.current = followOutput
        writeScrollTop(el, target, b, 'pin', 'bottom')
      }
      requestAnimationFrame(() => {
        pinToBottom(behavior)
        // Settle: the tail window only just committed and its rows (widgets,
        // markdown) may finish measuring over the next few frames, moving the
        // true bottom down — otherwise an instant jump lands on a stale,
        // slightly-short target ("doesn't reach the end"). Re-pin over a few
        // frames so it lands exactly at the bottom. Skipped for smooth scrolls
        // (an instant re-pin mid-glide would cut the animation short); ongoing
        // streaming growth is handled by the ResizeObserver follow instead.
        if (behavior !== 'auto') return
        let n = 0
        const settle = () => {
          if (!el.isConnected || !stickRef.current) return
          pinToBottom('auto')
          if (++n < 3) requestAnimationFrame(settle)
        }
        requestAnimationFrame(settle)
      })
    },
    [overscan, followOutput, followEdge, scrollerRef, writeScrollTop, restoreOwnsPosition, itemsRef, setWindowRange, stickRef],
  )

  return { pinAuto, forcePin, scrollToBottom, scrollToIndex, onFollowScroll, cancelHeldPinRetry, prePaintRepin, followResizeBatch }
}

/** The follow owner's layout effects, which must run after the shift
 *  compensation's (the facade calls this right after useShiftCompensation). */
export function useFollowPlacementPins<T>(ctx: {
  itemCount: number
  overscan: number
  sessionId: string
  scrollerRef: RefObject<HTMLDivElement | null>
  leadingOffset: (el: HTMLElement) => number
  itemsRef: Ref<T[]>
  getKeyRef: Ref<(item: T, index: number) => string>
  getStableIdRef: Ref<((item: T, index: number) => string) | undefined>
  setWindowRange: SetWindowRange
  /** Moves a host's retained range (a native selection's rows) by the
   *  measured displacement of its rows; see WindowState. */
  shiftRetainedRange: (delta: number) => void
  follow: Pick<FollowState, 'followEdge' | 'stickRef' | 'lastHardInputAtRef' | 'pinCascadeUntilRef' | 'writeScrollTop'>
  pinning: Pick<Pinning, 'pinAuto' | 'forcePin'>
  /** Caps the rows mounted above the viewport for a few frames (see
   *  WindowOperations.stageLeadingOverscan). */
  stageLeadingOverscan: () => void
}): void {
  const {
    itemCount, overscan, sessionId, scrollerRef, leadingOffset, itemsRef, getKeyRef, getStableIdRef,
    setWindowRange, shiftRetainedRange, stageLeadingOverscan,
  } = ctx
  const { followEdge, stickRef, lastHardInputAtRef, pinCascadeUntilRef, writeScrollTop } = ctx.follow
  const { pinAuto, forcePin } = ctx.pinning

  // ---- Leading chrome: content ABOVE the list inside the scroller ----
  // The rows and the scroller's own box are observed. In the top-down layout
  // the shell also wraps its leading slot in `leadingRef`, whose resizes reach
  // the measured residual for a released reader (measurement.ts). In the
  // bottom layout what sits between the scroll origin and the first row is
  // not observed -- a paging bar that mounts once the server reports unloaded
  // history, a header band the host renders above the rows. That chrome
  // mounting or resizing moves every row by its height with
  // no ResizeObserver seeing it and no scroll event: on Chromium native scroll
  // anchoring silently carries a bottom-pinned reader through it, on WebKit
  // (no anchoring) the reader is left the chrome's height short of the end.
  // Measured on the phone rig: the earlier-messages bar mounting 46px after
  // the entry pin, and nothing to bring the reader back.
  //
  // Re-evaluate the bottom pin whenever the leading offset changes between
  // commits, while following. pinAuto's predicate decides: a reader resting on
  // our last write with no input is carried to the live bottom (idempotent on
  // Chromium, where anchoring already moved them there); anyone else is left
  // alone. Measured only while following -- released readers own their position
  // -- and reset on release so a stale value cannot fire on re-engagement.
  const leadingChromeRef = useRef(-1)
  // The first value is only a baseline (nothing to compare it with), so it is
  // read on the next frame instead of in this commit: in the commit that opens
  // a session, reading it would force a layout of the whole page. A commit that
  // lands before that frame has no baseline either, so it waits for the same
  // frame.
  // An unmount before that frame leaves the callback to find the scroller
  // detached, and it does nothing.
  const leadSeedFrameRef = useRef(0)
  const leadSessionRef = useRef(sessionId)
  useLayoutEffect(() => {
    const el = scrollerRef.current
    // Another session's chrome is no baseline for this one's: a session that
    // opens is measured afresh, as on mount.
    if (leadSessionRef.current !== sessionId) {
      leadSessionRef.current = sessionId
      leadingChromeRef.current = -1
    }
    if (!el || !stickRef.current) {
      cancelAnimationFrame(leadSeedFrameRef.current)
      leadSeedFrameRef.current = 0
      leadingChromeRef.current = -1
      return
    }
    if (leadingChromeRef.current < 0) {
      if (leadSeedFrameRef.current) return
      leadSeedFrameRef.current = requestAnimationFrame(() => {
        leadSeedFrameRef.current = 0
        if (el.isConnected && stickRef.current && leadingChromeRef.current < 0) leadingChromeRef.current = leadingOffset(el)
      })
      return
    }
    const lead = leadingOffset(el)
    const prev = leadingChromeRef.current
    leadingChromeRef.current = lead
    if (prev < 0 || Math.abs(lead - prev) <= 0.5) return
    if (inspectorOn()) devLog('LEAD', `${Math.round(prev)}->${Math.round(lead)} y=${Math.round(el.scrollTop)}`)
    // Same settle gate as the pre-paint pin: a gesture in flight outranks this
    // correction, and the post-paint RO pin still covers a parked reader.
    if (pinSuppressedNow(performance.now(), lastHardInputAtRef.current, pinCascadeUntilRef.current, SCROLL_SETTLE_MS)) return
    // TOP EDGE: leading chrome sits between the follower and the newest row,
    // and pinAuto's race guard would read an anchoring shift through it as the
    // reader leaving. Leading chrome changing is not the reader, so re-write 0
    // directly.
    if (followEdge === 'top') {
      if (el.scrollTop > 0) forcePin()
      return
    }
    pinAuto()
  })
  const prevItemCountRef = useRef(itemCount)
  // Tail identity of the previous commit, session-scoped. What separates a
  // bulk PREPEND (idle history prefetch landing hundreds of rows ABOVE a
  // reader legitimately followed at the bottom — reading or typing) from a
  // bulk hydration REPLACE (thin optimistic list swapped for the full
  // conversation): a prepend keeps the tail item, a replace does not.
  const prevTailKeyRef = useRef<{ session: string; key: string } | null>(null)
  // First-row identity of the previous commit, session-scoped. Where that row
  // lands is how far a growth with an unchanged tail moved the rows above the
  // tail: a front prepend moves it down by the page, growth at the live tail (a
  // thinking row spliced in before the streaming reply) leaves it at 0. The
  // stable id survives a page that joins the top turn and renames its lead.
  const prevFirstIdRef = useRef<{ session: string; id: string } | null>(null)
  // Head identity of the previous commit, the top edge's counterpart: with the
  // newest rows at index 0, a replaced head under bulk growth is hydration.
  const prevHeadKeyRef = useRef<{ session: string; key: string } | null>(null)
  useLayoutEffect(() => {
    const el = scrollerRef.current
    if (!el) return
    const growth = itemCount - prevItemCountRef.current
    prevItemCountRef.current = itemCount
    const items = itemsRef.current
    const tail = itemCount > 0 ? items[itemCount - 1] : undefined
    const tailKey = tail !== undefined ? getKeyRef.current(tail, itemCount - 1) : null
    const first = itemCount > 0 ? items[0] : undefined
    const stableId = getStableIdRef.current
    const firstId = first !== undefined ? (stableId ? stableId(first, 0) : getKeyRef.current(first, 0)) : null
    const prevTail = prevTailKeyRef.current
    const prevFirst = prevFirstIdRef.current
    prevTailKeyRef.current = tailKey !== null ? { session: sessionId, key: tailKey } : null
    prevFirstIdRef.current = firstId !== null ? { session: sessionId, id: firstId } : null
    const headKey = first !== undefined ? getKeyRef.current(first, 0) : null
    const prevHead = prevHeadKeyRef.current
    prevHeadKeyRef.current = headKey !== null ? { session: sessionId, key: headKey } : null
    if (growth <= 0) return
    // TOP EDGE. The bottom rules below read growth through the TAIL, which is
    // the history end here: a new turn at the head leaves the tail unchanged
    // and would be misread as a bulk prepend (window shifted, pinned to the
    // bottom), and an older page landing at the end changes the tail and
    // would be misread as hydration. So the top edge has its own branch,
    // keyed on the HEAD:
    //   - released reader: nothing. Rows inserted above them are the shift
    //     compensation's to hold (TRIGGER 1 for a head insert), rows appended
    //     at the end are below them and invisible.
    //   - follower: write 0, pre-paint, whenever they are off it. At exactly 0 the new
    //     head rows push everything down with no browser fight; inside the
    //     re-engage band native anchoring would carry the reader past the new
    //     rows, so the write is what keeps them in view. A forced pin, not
    //     pinAuto: the anchoring shift reads as the reader leaving to its race
    //     guard.
    //   - follower, bulk growth with a REPLACED head: hydration, the head-side
    //     twin of the tail rule below. Remount the head window first.
    if (followEdge === 'top') {
      if (!stickRef.current) return
      const headReplaced = !(prevHead !== null && prevHead.session === sessionId && prevHead.key === headKey)
      if (growth > overscan + 1 && headReplaced) setWindowRange(liveWindow(itemCount, overscan, 'top'))
      // Hardware input arrives before the browser's scroll event. Do not let
      // this automatic growth pin cancel a gesture whose scrollTop move has
      // landed but whose event has not yet released follow.
      const growthPinSuppressed = () => pinSuppressedNow(
        performance.now(),
        lastHardInputAtRef.current,
        pinCascadeUntilRef.current,
        SCROLL_SETTLE_MS,
      )
      if (!growthPinSuppressed() && el.scrollTop > 0) forcePin()
      const id = requestAnimationFrame(() => {
        if (!el.isConnected || !stickRef.current || growthPinSuppressed()) return
        if (el.scrollTop > 0) forcePin()
      })
      return () => cancelAnimationFrame(id)
    }
    // BULK growth while followed is history hydration, not streaming: the
    // slot-detail fetch resolving and REPLACING a thin optimistic list (e.g.
    // a lone WS streaming bubble that landed before the fetch — it consumed
    // the slot-entry one-shot pin) with the full conversation. Routing that
    // through pinAuto smooth-glides from the top across hundreds of
    // virtualized rows, visibly "paging" through the conversation and often
    // landing short while heights are still estimates. Treat it like slot
    // entry instead: remount the tail window and force-pin instantly.
    // Gated on stick so a "load older" prepend while the user reads history
    // is never yanked to the bottom.
    // A bulk PREPEND with an unchanged tail must NOT take the force-pin path:
    // the reader's bottom content is untouched (the prepend compensation holds
    // the view), and force-pinning both remounts the tail window (a visible
    // flash under a reader typing at the bottom) and races the async scroll
    // event of a reader who JUST started scrolling up — yanking them back to
    // the bottom. Only a REPLACED tail is hydration.
    const bulkPrepend = prevTail !== null && prevTail.session === sessionId && prevTail.key === tailKey
    if (growth > overscan + 1 && stickRef.current && !bulkPrepend) {
      setWindowRange(tailWindow(itemCount, overscan))
      // The rows above the viewport are only overscan: mount them over the
      // next frames, so the frame that shows the opened session is not held
      // up by rendering rows nobody can see yet.
      stageLeadingOverscan()
      forcePin()
      const id = requestAnimationFrame(() => {
        // Recheck stick: the user can scroll up between the synchronous pin
        // and this frame — the scroll handler releases stick, and an
        // unconditional forcePin here would yank them back and re-arm follow.
        if (!el.isConnected || !stickRef.current) return
        forcePin()
      })
      return () => cancelAnimationFrame(id)
    }
    // A prepend with an unchanged tail never takes the pin/force-pin paths --
    // but a reader FOLLOWED AT THE BOTTOM still needs their view held: the
    // upward-shift compensations (triggers 2/3) are gated on !stick, so with
    // an early return alone nobody re-anchored the bottom and every idle
    // prefetch landing shoved the parked view by the prepended height
    // (momentum rig: 32 anchor jumps, worst ~3700px, all while parked).
    // Re-target the bottom SYNCHRONOUSLY in this same layout effect -- pre-
    // paint, so the parked reader never sees an intermediate frame.
    if (bulkPrepend && growth > 0) {
      // STICK ONLY: rebase the numeric window and re-target the bottom
      // pre-paint (a followed reader has no other guardian; the anchor
      // compensations are !stick by design and pinAuto is post-paint).
      // NOT-STICK is owned by the part-1/part-2 anchor machinery -- doing
      // it here too double-shifted the window (anti-loop test pins this).
      if (stickRef.current) {
        const firstDisplacement = prevFirst?.session === sessionId
          ? items.findIndex((item, index) => (stableId ? stableId(item, index) : getKeyRef.current(item, index)) === prevFirst.id)
          : -1
        // A retained range names rows, so move it only when those rows moved.
        if (firstDisplacement > 0) shiftRetainedRange(firstDisplacement)
        setWindowRange((r) => ({
          start: Math.min(itemCount, r.start + growth),
          end: Math.min(itemCount, r.end + growth),
        }))
        const target = bottomTarget({ scrollTop: el.scrollTop, scrollHeight: el.scrollHeight, clientHeight: el.clientHeight })
        writeScrollTop(el, target, 'auto', 'pin', 'jump')
      }
      return
    }
    // Pin synchronously (pre-paint) so a new message appears at the bottom
    // without a flicker, then once more next frame after its real height is
    // known. Both go through the race-proof pinAuto.
    pinAuto()
    const id = requestAnimationFrame(() => {
      if (!el.isConnected) return
      pinAuto()
    })
    return () => cancelAnimationFrame(id)
  // eslint-disable-next-line react-hooks/exhaustive-deps -- re-pin triggers are deliberate; the rest resolves via refs
  }, [itemCount, overscan, pinAuto, forcePin, scrollerRef])
}
