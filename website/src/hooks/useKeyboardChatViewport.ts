import { createContext, useEffect, type RefObject } from 'react'
import { useReducedMotion } from 'framer-motion'
import { useIsTouchDevice } from './useIsTouchDevice'
import { pinchZoomed } from './useVisualViewport'
import { DEFAULT_BOTTOM_THRESHOLD, followAnchorMode } from './virtualizer/FollowController'
import { registerModuleStateReset } from '../lib/moduleStateReset'
import { roomUnderComposer } from '../utils/composerFoot'
import { deepActiveElement, isTypingElement } from '../utils/editableTarget'
import { focusWithoutPan, pansToFocusedField, watchFieldTaps } from '../utils/focusWithoutPan'
import { coverBottom, coveredHeight, visibleHeight } from '../utils/keyboardCover'
import { BACK_LAG_MS, Descent, FRAME_MS, easing, joining, landing, springAt, springFrames, springVelocity, turnedOver, type Spring } from '../utils/keyboardSpring'
import { keyboardStart, startPutRight } from '../utils/keyboardStart'
import { markSlideSettling } from '../utils/panelSlide'
import { safeGetItem, safeSetItem } from '../utils/safeStorage'

// How tall the page is with no keyboard, at the width it was measured at. The page keeps it as `--rest-vh`.
let view = { width: 0, height: 0 }

/** Width and height come from one layout: the visual viewport can turn a frame before the page does. */
const pageWidth = () => document.documentElement.clientWidth

function forgetView(): void {
  view = { width: 0, height: 0 }
  document.documentElement.style.removeProperty('--rest-vh')
  window.removeEventListener('resize', forgetTurnedView)
}

/** A page of another width has another height. Until that is measured, `1vh` stands in. */
function forgetTurnedView(): void {
  if (Math.abs(pageWidth() - view.width) >= 0.5) forgetView()
}

export function __resetRestingViewForTests(): void { forgetView() }
registerModuleStateReset(__resetRestingViewForTests)

// How many panes hold an app frame at its resting height. The last one lets it go.
const holders = new WeakMap<HTMLElement, number>()

export const KeyboardChatViewportContext = createContext(false)
// A visible area this much shorter than the resting one has a keyboard over it.
const KEYBOARD_MIN_PX = 80
// On a phone with a keyboard up the page has under half of the screen's height, and without one over four fifths.
const SHORT_PAGE_SHARE = 2 / 3
// The spring rate of the iOS keyboard, up and down alike, measured frame by frame at 60 fps.
export const KEYBOARD_RATE = 23.5
// The keyboard has been moving this long when the page is first laid out for it.
// The decision tray times its own reply box by it too (decisionCards/tray/DecisionTray.tsx).
export const REPORT_LAG_MS = 35
// The keyboard sets off this long after the tap. Any other time was not measured on one.
const SHORTEST_LEAD_MS = 20
export const LONGEST_LEAD_MS = 250
// Until a frame tells when the keyboard sets off (`keyboardStart`), the slide is timed this much after the last one was: if
// it is ahead of the keyboard, all of what it is ahead by is seen in one step.
const LEAD_SPARE_MS = 25
// The first keyboard on a phone is taken to be this share of the screen's height, less than any was measured to be, and this
// long after the tap. The rest of its way is added once the page is laid out for it.
const FIRST_SHARE = 0.35
const FIRST_LEAD_MS = 90
// Two frames this far apart had the page busy between them. What it was told then came late.
export const BUSY_MS = 50
// A field left by its own Done key loses focus as the keyboard sets off. One left this
// soon after a touch in the page was left by that, and the keyboard follows a little later.
export const TAP_BLUR_MS = 500
export const BLUR_LEADS_MS = 32
// Tapped again on its way down, the page is not shown until the keyboard has turned round. What went on
// down meanwhile would be seen as one jump, so it stays, for no longer than a keyboard takes to come.
export const TURN_WAIT_MS = LONGEST_LEAD_MS + REPORT_LAG_MS
// The phone shows none of the page's frames for a while after the keyboard sets off (measured: 53 to 71 ms),
// though the page may draw them. It shows them again as the page gets its height back. One that
// has not been told of that by now goes anyway.
export const LONGEST_STILL_MS = 100
// The blur can come late. When the page's height tells of a start this far from the
// one taken, it is right: the phone has drawn nothing of the slide by then.
const BLUR_LATE_MS = 25
// The browser's bottom bar, and the gap iOS leaves between the page and the keyboard.
const BOTTOM_BAR_MAX_PX = 84
const KEYBOARD_GAP_PX = 20
// A page that ends this little above the end of the view has only its own margin there.
const PAGE_MARGIN_PX = 16
// A tapped field whose keyboard has not shown by now has a hardware keyboard.
export const EXPECT_MS = 700
// No phone is wider than this, upright. A tablet can have a keyboard of its own, or one that floats.
const PHONE_MAX_PX = 700
// While the pane is held above a keyboard, look again this often: the phone can
// put the keyboard away without a last event.
const RECHECK_MS = 250
const LONGEST_SLIDE_MS = 1000
// The decision cards, whose reply box brings a keyboard up over the same page.
const CARDS = '[data-testid="decision-tray-area"]'
const KEYBOARD_LS_KEY = 'mc-keyboard-size'

/** The last keyboard at one viewport width: its height, and how long after the tap it moved. */
interface SeenKeyboard { height: number; lead: number }

function readAllSeen(): Record<string, SeenKeyboard | null | undefined> {
  try { return JSON.parse(safeGetItem(KEYBOARD_LS_KEY) ?? '{}') ?? {} } catch { return {} }
}

export function readSeen(width: number): SeenKeyboard | undefined {
  const seen = readAllSeen()[Math.round(width)]
  return seen && seen.height > KEYBOARD_MIN_PX && seen.lead >= 0 ? seen : undefined
}

/** *seen* null: a tap brought none up, so none is waited for until one is seen. */
export function writeSeen(width: number, seen: SeenKeyboard | null): void {
  safeSetItem(KEYBOARD_LS_KEY, JSON.stringify({ ...readAllSeen(), [Math.round(width)]: seen }))
}

/** Zoom Level draws a pixel of the page this much larger (utils/viewportScale.ts). The screen and the keyboard stay as they are. */
const pageScale = () => window.visualViewport?.scale || 1

/**
 * How far the keyboard travels before it reaches the bottom of the page, on a phone that
 * lays the page out above it. *height*: the page's own, with no keyboard, at *width*.
 */
export function keyboardBelow(width: number, height: number): number {
  if (!pansToFocusedField() || width > height) return 0
  // The screen's own sides may or may not turn with it, and the browser's own zoom makes the page taller than either.
  const scale = pageScale(), bar = Math.max(window.screen.height, window.screen.width) - height * scale
  return Math.max(0, (bar < 0 ? BOTTOM_BAR_MAX_PX : Math.min(BOTTOM_BAR_MAX_PX, bar)) - KEYBOARD_GAP_PX) / scale
}

/** The keyboard a tap on an upright phone brings up, as far as is known before it is seen. */
export function likelyKeyboard(width: number): SeenKeyboard | undefined {
  const seen = readSeen(width), { height, width: across } = window.screen
  if (seen && isLead(seen.lead)) return seen
  if (!pansToFocusedField() || readAllSeen()[Math.round(width)] === null || !(Math.min(height, across) <= PHONE_MAX_PX) || width > window.innerHeight) return undefined
  return { height: seen?.height ?? Math.round(Math.max(height, across) * FIRST_SHARE / pageScale()), lead: FIRST_LEAD_MS }
}

/** The time kept for the next tap. A phone's differs from tap to tap, and too early shows as a big first step, too late as a covered box. One no keyboard takes is not counted. */
export const nextLead = (now: number, last?: number) => (!last || !isLead(last) ? now : isLead(now) ? Math.round((now + last) / 2) : last)

export const isLead = (ms: number) => ms >= SHORTEST_LEAD_MS && ms <= LONGEST_LEAD_MS

interface Motion {
  spring: Spring
  /** On the way down it is drawn frame by frame instead, so a phone that stops drawing cannot run ahead of what is on screen. */
  descent?: Descent
  /** The pane's height after `ms`, where it is not the spring's own. */
  way?: (ms: number) => number
  /** When the keyboard set off, as far as known at the start. */
  starts: number
  /** The pane's laid-out height, which stays put while the parts slide. */
  tall: number
  animations: Animation[]
  /** They stay at rest this long first. The phone runs them by itself from the tap on, however busy the page is when it is time to go. */
  rests: number
  /** It goes up from rest, on a phone that times its keyboard as measured here. */
  fresh: boolean
  /** The messages' scroll offset at `tall`, and what it would be in a pane `h` tall. */
  scrollTop: number
  scrollAt: (h: number) => number
  /** Its start was taken from the tap or the blur, and the page has yet to be laid out for the keyboard. */
  guessed: boolean
  /** A frame told when the keyboard sets off. */
  sure?: boolean
  /** The messages go all of the way the composer goes, so one box moves both. */
  asOne: boolean
}

/**
 * Keep the message list and composer above the keyboard, and move them with it.
 *
 * The pane is laid out once per keyboard move, at the taller of the two heights.
 * The composer and the messages then slide on the compositor, so nothing is laid
 * out again until they arrive. The pane has a height of its own only while a
 * field in it has focus or it is moving. At rest the stylesheet decides, so no
 * missed event can leave a gap below the composer.
 *
 * iOS lays the whole page out at its final height as the keyboard starts to move.
 * The app frame keeps its resting height for as long as the keyboard is up, and the
 * messages reach down behind it, so there is never bare page where it has yet to
 * come or has already left.
 */
export function useKeyboardChatViewport(slot: RefObject<HTMLElement | null>, pane: RefObject<HTMLElement | null>): boolean {
  const touch = useIsTouchDevice()
  const reduced = useReducedMotion()
  const enabled = touch && typeof window !== 'undefined' && !!window.visualViewport

  useEffect(() => {
    const outer = slot.current
    const inner = pane.current
    const vv = window.visualViewport
    if (!enabled || !outer || !inner || !vv) return
    let started = false
    let closing = false
    let frame = 0
    let drawing = 0
    let pulsing = 0
    let lastFrame = 0
    let lastGap = 0
    let undrawn = false
    let recheck = 0
    let width = 0
    let slotHeight = 0
    let viewportWidth = vv.width
    let pageHeight = 0
    let viewportBottom = vv.offsetTop + vv.height
    let viewportMoved = false
    let restingViewportHeight = vv.height
    let target = 0
    let motion: Motion | undefined
    let caretless: HTMLElement | undefined
    let moving: HTMLElement | undefined
    // The keyboard a tap is about to bring up, until the phone reports it.
    let expected: { height: number; since: number; starts: number } | undefined
    // The tap whose keyboard has yet to be told of by a frame, and how long the last one took.
    let tapped: { at: number; lead: number } | undefined
    let remembered = 0
    // The most of the page the keyboard has taken since it last came up.
    let taken = 0
    // How far the pane goes on under the end of what is seen, with a keyboard up.
    let sunk = 0
    // How far the app frame goes on under it after a turn, when it is not held.
    let reached = 0
    // The page as it was then.
    let turnedPage: { height: number; width: number } | undefined
    // When the field took focus with no keyboard up, and how long after that the keyboard moved.
    let focusedAt: number | undefined
    let lead: number | undefined
    const appFrame = pansToFocusedField() ? outer.closest<HTMLElement>('[data-testid="app-frame"]') : null
    // The app frame's own height, which it does not show while it is held.
    const probe = document.createElement('div')
    Object.assign(probe.style, { position: 'fixed', width: '0', visibility: 'hidden', height: '100vh' })
    probe.style.height = '100dvh'
    document.body.append(probe)
    // `under`: taken with the keyboard up, from a page that was turned.
    let resting: { height: number; width: number; under: boolean } | undefined
    // With a keyboard up the phone counts every vh, svh, lvh and dvh by the page it leaves. Pictures and videos in
    // the messages are as tall as the page allows, so they go by the page without one (`--rest-vh`).
    const fullView = document.createElement('div')
    Object.assign(fullView.style, { position: 'fixed', width: '0', visibility: 'hidden', height: '100vh' })
    if (appFrame) document.body.append(fullView)
    let refocusedAt = performance.now()
    const restView = () => {
      if (!appFrame) return
      forgetTurnedView()
      // A field in a frame of its own can have the keyboard up too.
      if (isTyping() || deepActiveElement()?.tagName === 'IFRAME') { refocusedAt = performance.now(); return }
      if (pinchZoomed()) return
      const { height } = fullView.getBoundingClientRect()
      // It only grows for a while after the focus moved: a keyboard on its way out is still taken off for a moment.
      if (height === view.height || (height < view.height && performance.now() - refocusedAt < LONGEST_SLIDE_MS)) return
      view = { width: pageWidth(), height }
      document.documentElement.style.setProperty('--rest-vh', `${(height / 100).toFixed(3)}px`)
      // The page can be turned with a field in use, or once the chat is left.
      window.addEventListener('resize', forgetTurnedView)
    }
    // When the frame was held, or the focus last moved while it was.
    let heldAt: number | undefined
    let blurredAt = 0
    let touchedAt = -Infinity
    let wasShortened = 0
    // This phone lays the page out above its keyboard. Its own word for what is seen comes some frames later.
    let laysOut = false
    // What the phone last told of the view, once the page has its height back: it still has the keyboard in it.
    let stale: number | undefined

    const messages = () => inner.querySelector<HTMLElement>('[data-keyboard-messages]')
    const dock = () => inner.querySelector<HTMLElement>('[data-keyboard-dock]')
    /** The box both are in. Moved as two, they were seen to reach the screen a frame apart. */
    const whole = () => inner.querySelector<HTMLElement>('[data-keyboard-slide]')
    /** The message box of an opening chat, drawn over the one box. It goes where the composer goes. */
    const cover = () => inner.querySelector<HTMLElement>('[data-keyboard-cover]')
    const isTyping = () => isTypingElement(deepActiveElement())
    const isFocused = () => outer.contains(document.activeElement) && isTyping()
    const inCards = () => isTyping() && !!document.activeElement?.closest(CARDS)
    /** The pane's height with no keyboard over it. */
    const fullHeight = () => {
      const css = getComputedStyle(outer)
      const bottom = outer.getBoundingClientRect().bottom - (parseFloat(css.borderBottomWidth) || 0) - (parseFloat(css.paddingBottom) || 0)
      return bottom - inner.getBoundingClientRect().top
    }
    /** The pane's own height, or none. The messages reach down behind the keyboard while the frame is held. */
    const setHeight = (value?: number) => {
      // Use whole pixels to match the message list's clientHeight.
      inner.style.height = value === undefined ? '' : `${Math.round(value)}px`
      const list = messages()
      if (list) coverBottom(list, value === undefined || heldAt === undefined ? 0 : Math.max(0, Math.round(fullHeight()) - Math.round(value)))
    }

    const release = () => {
      if (appFrame && heldAt !== undefined) {
        // Another pane can hold the same frame.
        const others = (holders.get(appFrame) ?? 1) - 1
        holders.set(appFrame, others)
        if (!others) appFrame.style.height = ''
      }
      heldAt = undefined
    }
    /** Nothing is measured before the first use, so a page turned until then still has the height of the other way up. */
    const turnBeforeUse = () => {
      if (started || Math.abs(viewportWidth - vv.width) < 0.5) return
      restingViewportHeight = vv.height
      viewportWidth = vv.width
    }
    /** Keep the app frame at its resting height while a keyboard is over it. */
    const hold = () => {
      if (!appFrame || heldAt !== undefined) return
      if (restingViewportHeight - vv.height <= KEYBOARD_MIN_PX) resting = { height: appFrame.getBoundingClientRect().height, width: vv.width, under: isUp() }
      if (!resting || Math.abs(resting.width - vv.width) >= 0.5) return
      heldAt = performance.now()
      holders.set(appFrame, (holders.get(appFrame) ?? 0) + 1)
      appFrame.style.height = `${resting.height}px`
    }
    /** How much shorter the page has been laid out for the keyboard than the held frame. */
    const shortened = () => heldAt === undefined || !resting ? 0 : resting.height - probe.getBoundingClientRect().height
    /** How much shorter the slot would be if the app frame were not held. Without focus the pane is on its way to its full height. */
    const cut = () => isFocused() ? shortened() : 0
    /** The page has the height back that a keyboard took from it. */
    const isBack = () => (laysOut ? shortened() : restingViewportHeight - vv.height) < KEYBOARD_MIN_PX
    /**
     * A page laid out above its keyboard has nothing to scroll to: the phone moved it to show the field. One turned with the
     * keyboard up has let go of its frame, and is moved while it still has the height of the other way up.
     */
    const unscroll = () => {
      if (!window.scrollY && !vv.offsetTop || pinchZoomed()) return
      if (shortened() > KEYBOARD_MIN_PX || (laysOut && heldAt === undefined && isFocused())) window.scrollTo(0, 0)
    }
    /** Turned with the keyboard up, the frame is not held. A page much shorter than the screen tells of the keyboard then. */
    const isShort = () => {
      if (!laysOut) return false
      const { width: a, height: b } = window.screen, upright = vv.width * pageScale() <= Math.min(a, b) + 1
      return vv.height * pageScale() < (upright ? Math.max(a, b) : Math.min(a, b)) * SHORT_PAGE_SHARE
    }
    /** The page has not grown since it was seen like that, so the keyboard is still up. The view can be told of late. */
    const isUp = () => !!turnedPage && Math.abs(turnedPage.width - vv.width) < 0.5 && probe.getBoundingClientRect().height < turnedPage.height + KEYBOARD_MIN_PX
    /** Until the keyboard is away, a frame that is not held goes on behind it by what is empty below the composer. */
    const reachDown = () => {
      if (!appFrame || heldAt !== undefined || holders.get(appFrame)) { reached = 0; return }
      let under = 0
      if (isFocused() && !pinchZoomed() && isShort()) {
        const margin = appFrame.getBoundingClientRect().bottom - inner.getBoundingClientRect().top - fullHeight()
        under = Math.round((margin > 0 && margin <= PAGE_MARGIN_PX ? margin : 0) + roomUnderComposer(dock()))
      }
      if (under) turnedPage = { height: probe.getBoundingClientRect().height, width: vv.width }
      if (under === reached) return
      reached = under
      appFrame.style.height = under ? `calc(100dvh + ${under}px)` : ''
    }
    /** Let go of the app frame once nothing keeps a keyboard over it. */
    const releaseIfDone = () => {
      if (heldAt === undefined) return
      const waited = !motion && performance.now() - heldAt > EXPECT_MS
      const covered = Math.max(shortened(), restingViewportHeight - vv.height) > KEYBOARD_MIN_PX
      const elsewhere = isTyping() && !isFocused() && !inCards()
      if (Math.abs(viewportWidth - vv.width) < 0.5 && !elsewhere && !(waited && !(covered && isTyping()))) return
      release()
      // The blur moved no keyboard, so it must not hold the frame again.
      closing = false
      watch()
    }

    /** Keep the size of the keyboard on screen for the next tap. */
    const remember = () => {
      const height = restingViewportHeight - vv.height, before = taken
      taken = isFocused() && height > KEYBOARD_MIN_PX ? Math.max(taken, height) : 0
      // One that got lower can be on its way out, in steps.
      if (!taken || height < before || height === remembered) return
      remembered = height
      const last = readSeen(vv.width)?.lead
      writeSeen(vv.width, { height, lead: lead === undefined ? last ?? 0 : nextLead(lead, last) })
      lead = undefined
    }
    /** The keyboard's place `since` ms ago, and how fast it was changing. It can be below the pane. */
    const shown = (since = 0) => {
      if (!motion) return { at: target, velocity: 0 }
      const { descent, way } = motion
      if (descent) return { at: motion.tall - descent.last, velocity: -descent.velocity(performance.now()) }
      const ms = Number(motion.animations[0].currentTime ?? 0) - motion.rests - since
      if (way) return { at: way(ms), velocity: (way(ms + 0.5) - way(ms - 0.5)) * 1000 }
      return { at: springAt(motion.spring, ms), velocity: springVelocity(motion.spring, ms) }
    }
    const below = () => appFrame ? keyboardBelow(vv.width, restingViewportHeight) + sunk : 0
    /** The page is laid out for a keyboard that has just set off. */
    const setOff = (now: number) => {
      const busy = Math.max(lastGap, pulsing ? now - lastFrame : 0) > BUSY_MS
      const began = busy && motion ? Math.min(motion.starts, now - REPORT_LAG_MS) : now - REPORT_LAG_MS
      const set = motion?.sure ? motion.starts : began
      if ((!busy || motion?.sure) && focusedAt !== undefined && isLead(set - focusedAt)) {
        lead = Math.round(set - focusedAt)
        remembered = 0
      }
      focusedAt = undefined
      if (!motion?.guessed) return
      motion.guessed = false
      if (missed(now)) { restart(began, now); return }
      const at = startPutRight(motion.starts, !!motion.sure, began)
      if (at === undefined) return
      if (shown().at < motion.tall - 0.5) retime(at, now)
      else restart(at, now)
    }
    /** A slide in sight goes over to a keyboard that set off at `began`, from where it is seen. */
    const retime = (began: number, now: number) => {
      if (!motion?.animations[0]) return
      const { spring, way, animations, rests } = motion
      const ran = Number(animations[0].currentTime ?? 0) - rests, old = way ?? ((ms: number) => springAt(spring, ms))
      const goes = easing(ms => springAt(spring, ms)), next = turnedOver(ms => old(ran + ms), ms => goes(now - began + ms))
      stop(motion)
      Object.assign(motion, { starts: now, fresh: false, way: next })
      play(motion, now)
    }
    const stop = (m: Motion) => {
      for (const animation of m.animations) {
        animation.onfinish = null
        animation.cancel()
      }
    }
    /** Send a slide that is still at rest off again, for a keyboard that set off at `began`. */
    const restart = (began: number, now: number) => {
      if (!motion) return
      stop(motion)
      motion.starts = began
      if (dock()) play(motion, now)
      else settle()
    }
    /** The page was busy from the tap on: the first frame of the slide would show it well on its way. */
    const missed = (now: number) => !!motion?.fresh && undrawn && now - lastFrame > BUSY_MS && now > motion.starts
    /** Watch for the frame that tells of the keyboard, and for the page being busy as a slide is due, until the page is laid out for it. */
    const pulse = (at: number, first = true) => {
      lastFrame = at
      undrawn = first
      pulsing = requestAnimationFrame(() => {
        pulsing = 0
        const now = performance.now()
        const told = tapped && !motion?.sure && motion?.fresh ? keyboardStart(now, lastFrame, tapped.at, tapped.lead) : undefined
        const late = missed(now)
        lastGap = now - lastFrame
        undrawn = false
        if (!motion?.guessed || motion.descent) return
        if (told) {
          // From now on there is no better guess.
          tapped = undefined
          motion.sure = told.sure
          restart(told.starts, now)
        } else if (late) restart(motion.starts, now)
        pulse(now, false)
      })
    }
    /** The page has its height back from a keyboard on its way out. */
    const setBack = (now: number) => {
      if (!motion?.guessed) return
      motion.guessed = false
      const began = now - BACK_LAG_MS
      if (Math.abs(motion.starts - began) >= BLUR_LATE_MS) motion.descent?.retime(began)
    }
    /**
     * iOS draws the caret itself, where the last layout or finished animation put
     * it, so it is wrong while a field slides. The new color also makes iOS draw it
     * again in the layout that ends the slide.
     */
    const hideCaret = () => {
      if (!motion || !isFocused()) return
      showCaret()
      caretless = deepActiveElement() as HTMLElement
      caretless.style.caretColor = 'transparent'
    }
    const showCaret = () => {
      if (caretless) caretless.style.caretColor = ''
      caretless = undefined
    }
    const clearMotion = () => {
      showCaret()
      if (drawing) cancelAnimationFrame(drawing)
      if (pulsing) cancelAnimationFrame(pulsing)
      drawing = pulsing = lastGap = 0
      undrawn = false
      if (!motion) return
      stop(motion)
      motion = undefined
      for (const el of [messages(), dock(), whole(), cover()]) if (el) el.style.translate = el.style.willChange = ''
      for (const el of [messages(), whole()]) if (el?.parentElement) el.parentElement.style.overflow = ''
    }
    /** The rows are where they will stay: what reads their places, such as the pinned message, can go on. */
    const rowsAtRest = () => {
      if (moving) markSlideSettling(moving, false)
      moving = undefined
    }
    /** Lay the pane out at its final height, with nothing left sliding. */
    const settle = () => {
      const list = messages()
      const top = list && motion ? list.scrollTop + motion.scrollAt(target) - motion.scrollTop : undefined
      if (motion && !isTyping()) release()
      clearMotion()
      setHeight(isFocused() ? target : undefined)
      if (list && top !== undefined && Math.abs(list.scrollTop - top) >= 0.5) list.scrollTop = top
      rowsAtRest()
      remember()
      watch()
    }
    /** How far the messages would be scrolled in a pane of any height. */
    const scrollPlan = (list: HTMLElement, at: number, next: number): Motion['scrollAt'] => {
      if (motion) {
        // The reader may have scrolled, or a reply grown, since the last plan.
        const { scrollAt, scrollTop } = motion
        const moved = list.scrollTop - scrollTop
        return h => Math.max(0, scrollAt(h) + moved)
      }
      const before = list.scrollTop
      // A pane with no height of its own, as when a field outside it is in use, is laid out for `next` already.
      // The list is never shorter than the room it keeps for the composer. It then goes on below a very short pane, and only its top tells what is over it.
      const box = inner.getBoundingClientRect()
      const above = Math.max(0, box.height - visibleHeight(list), list.getBoundingClientRect().top - box.top)
      const { paddingTop, paddingBottom } = getComputedStyle(list)
      const least = (parseFloat(paddingTop) || 0) + (parseFloat(paddingBottom) || 0) - coveredHeight(list) + above
      const messagesHeight = () => list.scrollHeight - coveredHeight(list)
      let content = messagesHeight() + above
      // Grown already, a list at its end has been put at the new end. Made shorter, it is still where it was.
      // One that follows its newest message goes to it at once, as it does when its size changes. Its own switch tells.
      const follows = list.style.overflowAnchor === followAnchorMode(true)
      const distance = follows ? 0 : Math.max(0, Math.min(content - at, list.scrollHeight - list.clientHeight) - before)
      if (list.scrollHeight <= list.clientHeight + 1) {
        // Nothing to scroll yet. Only a shorter pane can tell how tall the messages are.
        if (next >= at) return () => 0
        const { height } = inner.style
        setHeight(next)
        content = list.scrollHeight > list.clientHeight + 1 ? messagesHeight() + above : next
        setHeight(height ? parseFloat(height) : undefined)
      }
      // A list with an end of its own depth says so.
      if (distance <= (Number(list.dataset.keyboardMessages) || DEFAULT_BOTTOM_THRESHOLD)) return h => Math.max(0, content - distance - Math.max(h, least))
      return h => Math.min(before, Math.max(0, content - h))
    }
    /** Draw this frame of the way down, and the ones after it until it is there. Between two frames (*waits*) it is put where it was: a step is for a frame. */
    const draw = (now: number, waits = false) => {
      drawing = 0
      if (!motion?.descent) return
      const { descent, tall, scrollTop, scrollAt } = motion
      const away = waits ? descent.last : descent.at(now)
      if (away < 0.25 && descent.velocity(now) <= 0) { settle(); return }
      const list = messages(), one = motion.asOne && whole(), box = one || dock()
      for (const el of [box, cover()]) if (el) el.style.translate = `0px ${(-away).toFixed(2)}px`
      if (list && !one) list.style.translate = `0px ${(scrollTop - scrollAt(tall - away)).toFixed(2)}px`
      drawing = requestAnimationFrame(at => draw(at))
    }
    /**
     * The way up from halfway down, `ms` after the keyboard turned: from where the pane was last
     * drawn, by as much of what is left to go as the keyboard has gone, and never under its top edge. It is there when that is.
     */
    const turned = (from: Descent, spring: Spring, full: number, ms: number) => {
      const edge = (at: number) => full - springAt(spring, at), on = (at: number) => landing(edge(at), from.below)
      const end = full - spring.to, left = end - on(ms)
      const share = left > 0.5 ? (from.last - on(ms)) / left : 0
      return (at: number) => full - (at < ms ? from.last : Math.max(edge(at), on(at) + share * (end - on(at))))
    }
    /** Start the slides of `m`, which has none that run. */
    const play = (m: Motion, now: number) => {
      const { spring, tall, scrollTop, scrollAt } = m
      // From rest it can wait for a keyboard yet to come, or be behind one that has come.
      const waits = m.fresh ? Math.max(0, Math.ceil((m.starts - now) / FRAME_MS)) : 0
      const joins = m.fresh && !waits && m.starts < now
      if (m.fresh) m.way = joins ? joining(spring, tall, now - m.starts + FRAME_MS) : easing(ms => springAt(spring, ms))
      m.rests = waits * FRAME_MS
      const { positions, duration } = springFrames(m.way ?? (ms => springAt(spring, ms)), spring.to, tall)
      const shownAt = [...Array<number>(waits).fill(positions[0]), ...positions]
      const move = (el: HTMLElement, offset: (h: number) => number) => {
        const frames = shownAt.map(h => `0px ${offset(h).toFixed(2)}px`)
        // The end position is the element's own, so it holds even if the finish is never heard.
        el.style.translate = frames[frames.length - 1]
        const animation = el.animate({ translate: frames }, { duration: m.rests + duration, easing: 'linear', fill: 'backwards' })
        // The keyboard's own start sets the clock. One that joins late goes from the frame it is first drawn in.
        if (!joins) animation.startTime = m.starts - m.rests
        return animation
      }
      const list = messages(), one = m.asOne && whole(), box = one || dock()
      m.animations = [box, cover()].flatMap(el => el ? [move(el, h => h - tall)] : [])
      if (list && !one) m.animations.push(move(list, h => scrollTop - scrollAt(h)))
      if (m.animations[0]) m.animations[0].onfinish = settle
    }
    const slide = (next: number, full: number, startTime: number, guessed: boolean) => {
      const list = messages()
      const box = dock()
      // One that turns round does so where the keyboard did, which can be a moment ago.
      const now = performance.now(), since = Math.max(0, now - startTime)
      const from = shown(since)
      const at = motion ? Math.min(motion.tall, from.at) : target
      const down = motion?.descent, fresh = !!appFrame && !motion && at >= full - 0.5
      target = next
      if (!box || typeof box.animate !== 'function') { settle(); return }
      // With the frame held there is room for the whole pane, and the messages stay behind the keyboard.
      const tall = Math.max(at, next, motion?.tall ?? 0, heldAt === undefined ? 0 : full)
      // A pane at its full height has the keyboard below the page.
      const edge = (h: number) => h >= full - 0.5 ? h + below() : h
      const spring: Spring = { from: motion ? from.at : edge(at), to: edge(next), velocity: from.velocity, rate: KEYBOARD_RATE }
      const descent = appFrame && next >= full - 0.5 && at < next ? down ?? new Descent(startTime, tall - at, -from.velocity, below(), KEYBOARD_RATE, LONGEST_STILL_MS, isBack) : undefined
      let way: Motion['way']
      if (down && !descent) {
        const keyboard = down.keyboard(startTime)
        Object.assign(spring, { from: full - keyboard.at, velocity: -keyboard.velocity })
        way = turned(down, spring, full, since)
      }
      const plan = list ? scrollPlan(list, at, next) : () => 0
      clearMotion()
      setHeight(tall)
      if (list) {
        list.scrollTop = plan(tall)
      }
      const scrollTop = list?.scrollTop ?? 0
      // Scrolled up, the messages stay where they are read, and only the composer moves.
      const low = Math.min(at, next), one = whole()
      const asOne = !!one && !!list && Math.abs(scrollTop - plan(low) - (low - tall)) <= 1
      const parts = asOne ? [one] : list ? [box, list] : [box]
      // The messages slide up under the header, never over it.
      if (list) for (const el of parts) if (el !== box && el.parentElement) el.parentElement.style.overflow = 'clip'
      motion = { spring, descent, way, starts: startTime, tall, animations: [], rests: 0, fresh, scrollTop, scrollAt: plan, guessed, asOne }
      if (descent) {
        for (const el of parts) el.style.willChange = 'translate'
      } else play(motion, now)
      if (guessed && !descent) pulse(now)
      if (list && !moving) {
        moving = list
        markSlideSettling(list, true)
      }
      hideCaret()
      watch()
      if (descent) draw(now, true)
    }
    const measure = () => {
      releaseIfDone()
      restView()
      if (!started) return
      if (appFrame) unscroll()
      if (closing && !isTyping()) hold()
      reachDown()
      const rect = outer.getBoundingClientRect()
      const height = rect.height - cut()
      const widthChanged = Math.abs(width - rect.width) >= 0.5
      const bottom = vv.offsetTop + vv.height
      // Some phones lay the page out for the keyboard first, and send the event later.
      const relaid = Math.abs(height - slotHeight) >= KEYBOARD_MIN_PX
      if (relaid && height < slotHeight && Math.abs(width - rect.width) < 0.5 && isFocused()) setOff(performance.now())
      const short = shortened()
      if (wasShortened - short >= KEYBOARD_MIN_PX && !isFocused()) {
        setBack(performance.now())
        stale = vv.height
      } else if (short >= KEYBOARD_MIN_PX || heldAt === undefined || vv.height !== stale) stale = undefined
      wasShortened = short
      laysOut ||= short >= KEYBOARD_MIN_PX
      slotHeight = height
      // A keyboard changes the page or the view. A notice over the chat only takes room from the slot: nothing slides, and the reader stays put.
      const page = (appFrame ?? probe).getBoundingClientRect().height - cut()
      viewportMoved = bottom !== viewportBottom || (relaid ? isFocused() || page !== pageHeight : viewportMoved)
      pageHeight = page
      viewportBottom = bottom
      if (pinchZoomed()) {
        // Pinch zoom also shrinks the view. Let the browser handle it.
        // Zoom Level's page scale (utils/viewportScale.ts) is not a pinch, and
        // neither is a scale the browser dropped below it on a rotation.
        clearMotion()
        release()
        rowsAtRest()
        setHeight()
        target = inner.getBoundingClientRect().height
        viewportMoved = false
        return
      }
      if (Math.abs(viewportWidth - vv.width) >= 0.5) {
        // The viewport and page can finish rotating in different frames.
        restingViewportHeight = vv.height
        viewportWidth = vv.width
        expected = undefined
        lead = undefined
        taken = 0
      }
      restingViewportHeight = Math.max(restingViewportHeight, vv.height)
      const top = inner.getBoundingClientRect().top
      const full = fullHeight()
      const naturalBottom = top + full - rect.height + height
      const focused = isFocused()
      const keyboardOpen = focused && stale === undefined && restingViewportHeight - vv.height > KEYBOARD_MIN_PX
      let visibleBottom = stale === undefined ? bottom : vv.offsetTop + restingViewportHeight
      if (keyboardOpen) {
        expected = undefined
      } else if (expected && performance.now() - expected.since < EXPECT_MS) {
        visibleBottom = vv.offsetTop + restingViewportHeight - expected.height
      } else if (expected) {
        // No keyboard came: a hardware one is attached. Do not guess again.
        writeSeen(vv.width, null)
        remembered = 0
        expected = undefined
        viewportMoved = true
      }
      if (!focused && heldAt === undefined) restingViewportHeight = vv.height
      // After blur, the visible viewport can still have the old landscape height.
      // iOS leaves as much room over its bar of keys as under it. So with a keyboard up the last thing the composer
      // shows stands at the very end of what is seen, and what is empty below that goes on under it.
      const margin = restingViewportHeight - top - full
      const spare = margin > 0 && margin <= PAGE_MARGIN_PX ? margin : 0
      const sinks = reached > 0 || (focused && heldAt !== undefined && (keyboardOpen || !!expected || cut() >= KEYBOARD_MIN_PX))
      const room = sinks ? roomUnderComposer(dock()) : 0
      if (sinks) sunk = reached || spare + room
      const availableBottom = focused ? Math.min(naturalBottom + (sinks ? spare : 0), visibleBottom) + room : naturalBottom
      const next = Math.min(full, Math.max(0, availableBottom - top))
      width = rect.width
      if (Math.abs(next - target) < 0.5 && !widthChanged) {
        if (!motion) settle()
        return
      }
      // Smooth big keyboard jumps, and let a running motion use the latest height.
      const animated = !reduced && !widthChanged && (motion || closing || expected || (viewportMoved && Math.abs(next - target) >= KEYBOARD_MIN_PX))
      const left = closing && !focused
      viewportMoved = false
      closing = false
      if (animated) {
        const now = performance.now()
        const guessed = !motion && (!!expected || (left && !!appFrame))
        let starts = now
        if (!motion && expected) starts = expected.starts
        else if (appFrame) {
          if (left) starts = blurredAt + (motion || blurredAt - touchedAt > TAP_BLUR_MS ? 0 : BLUR_LEADS_MS)
          // The keyboard is taller or shorter than was thought: from where it is.
          else if (motion && !motion.descent && next <= target) starts = now
          else starts = next > target ? Math.max(focused ? 0 : blurredAt, now - BACK_LAG_MS) : now - REPORT_LAG_MS
        }
        slide(next, full, starts, guessed)
      } else {
        clearMotion()
        if (widthChanged) release()
        target = next
        settle()
        // Turned, the messages were wrapped again before the pane got its new height. One that follows its newest message is put back at it
        // in the same step, or the list takes the move for its reader's.
        const list = widthChanged ? messages() : null
        if (list?.style.overflowAnchor === followAnchorMode(true)) list.scrollTop = list.scrollHeight
      }
    }
    const schedule = () => {
      if (!frame) frame = requestAnimationFrame(() => { frame = 0; measure() })
    }
    /** Look again now and then, but only while the pane is moving or held above a keyboard. */
    const watch = () => {
      const held = !!motion || heldAt !== undefined || (isFocused() && (laysOut || target < fullHeight() - 0.5))
      if (held && !recheck) {
        recheck = window.setInterval(() => {
          const slides = motion?.animations[0]
          if (slides?.playState === 'finished') settle()
          // One that runs is left alone. Whatever it missed is looked at once it is there.
          else if (slides && !motion?.guessed && Number(slides.currentTime ?? 0) < LONGEST_SLIDE_MS) return
          measure()
        }, RECHECK_MS)
      } else if (!held && recheck) {
        window.clearInterval(recheck)
        recheck = 0
      }
    }
    const focus = () => {
      if (!isTypingElement(deepActiveElement())) return
      turnBeforeUse()
      closing = false
      motion?.descent?.stay(performance.now() + TURN_WAIT_MS)
      focusedAt = restingViewportHeight - vv.height <= KEYBOARD_MIN_PX ? performance.now() : undefined
      // Left and used again with the keyboard still up: the frame was held as short as the page, which is no rest to keep.
      if (heldAt !== undefined && resting?.under && isUp()) { release(); reachDown() }
      if (heldAt !== undefined) heldAt = performance.now()
      else if (restingViewportHeight - vv.height <= KEYBOARD_MIN_PX && !isUp()) hold()
      hideCaret()
      if (!inner.style.height) {
        // Start from the height on screen before handling keyboard resizes.
        // A rotation before the first focus changes the resting viewport height.
        if (Math.abs(viewportWidth - vv.width) >= 0.5) restingViewportHeight = vv.height
        started = true
        const slotNow = outer.getBoundingClientRect()
        width = slotNow.width
        slotHeight = slotNow.height - cut()
        viewportWidth = vv.width
        target = inner.getBoundingClientRect().height
        setHeight(target)
      }
      schedule()
    }
    const blur = () => {
      // Focus can leave before the browser starts its keyboard resize.
      closing = true
      blurredAt = performance.now()
      expected = undefined
      schedule()
    }
    /** A field anywhere takes or loses focus. The cards' reply box holds the frame as the composer does. */
    const refocus = () => {
      refocusedAt = performance.now()
      if (heldAt === undefined && inCards()) { turnBeforeUse(); hold() }
      if (heldAt === undefined) return
      heldAt = performance.now()
      schedule()
      watch()
    }
    const touched = () => { touchedAt = performance.now() }
    const unwatchTaps = watchFieldTaps(inner, '[data-composer-input]', (field, x, y) => {
      turnBeforeUse()
      // A field in use elsewhere normally has its keyboard up already. One in a frame of its own is told by the shorter page.
      const inFrame = !!appFrame && deepActiveElement()?.tagName === 'IFRAME' && view.height - fullView.getBoundingClientRect().height > KEYBOARD_MIN_PX
      if (!isTyping() && !inFrame && !isUp() && restingViewportHeight - vv.height <= KEYBOARD_MIN_PX) {
        // With no time to go by, or a slide still on its way down, the page being laid out tells of the keyboard. With reduced motion there is no slide to time.
        const seen = reduced ? readSeen(vv.width) : likelyKeyboard(vv.width), since = performance.now()
        expected = seen && !motion ? { height: seen.height, since, starts: since + seen.lead + LEAD_SPARE_MS } : undefined
        tapped = expected && seen ? { at: since, lead: seen.lead } : undefined
      }
      if (!focusWithoutPan(field, x, y)) {
        expected = undefined
        return false
      }
      if (expected) measure()
      return true
    })
    const observer = typeof ResizeObserver === 'undefined' ? undefined : new ResizeObserver(measure)
    observer?.observe(outer)
    if (appFrame) observer?.observe(probe)
    restView()
    outer.addEventListener('focusin', focus)
    outer.addEventListener('focusout', blur)
    if (appFrame) {
      window.addEventListener('touchend', touched, { capture: true, passive: true })
      document.addEventListener('focusin', refocus)
      document.addEventListener('focusout', refocus)
      window.addEventListener('scroll', unscroll, { passive: true })
    }
    vv.addEventListener('resize', schedule)
    vv.addEventListener('scroll', schedule)
    window.addEventListener('resize', schedule)
    window.addEventListener('orientationchange', schedule)
    window.addEventListener('pageshow', schedule)
    document.addEventListener('visibilitychange', schedule)
    window.screen.orientation?.addEventListener('change', schedule)
    if (outer.contains(document.activeElement)) focus()
    return () => {
      if (frame) cancelAnimationFrame(frame)
      if (recheck) window.clearInterval(recheck)
      clearMotion()
      rowsAtRest()
      release()
      if (reached && appFrame) appFrame.style.height = ''
      probe.remove()
      fullView.remove()
      unwatchTaps()
      observer?.disconnect()
      setHeight()
      outer.removeEventListener('focusin', focus)
      outer.removeEventListener('focusout', blur)
      window.removeEventListener('touchend', touched, { capture: true })
      document.removeEventListener('focusin', refocus)
      document.removeEventListener('focusout', refocus)
      window.removeEventListener('scroll', unscroll)
      vv.removeEventListener('resize', schedule)
      vv.removeEventListener('scroll', schedule)
      window.removeEventListener('resize', schedule)
      window.removeEventListener('orientationchange', schedule)
      window.removeEventListener('pageshow', schedule)
      document.removeEventListener('visibilitychange', schedule)
      window.screen.orientation?.removeEventListener('change', schedule)
    }
  }, [slot, pane, enabled, reduced])

  return enabled
}
