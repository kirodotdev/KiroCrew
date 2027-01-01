/**
 * A card's arm: the controls that commit an answer take no press for
 * `ARM_MS` after one of them appears, moves, comes into view or changes what
 * it does, so a press aimed at what was on screen before lands on nothing.
 * Every card that arms (the desktop agent panel's approval, question and
 * permissions cards) arms the same way, so the time and the attribute it
 * waits on are this file's own.
 *
 * - `COMMITS` marks each control that commits. `usePressArm` reads the place
 *   of each on the screen, the part of it in view, and its words, with the
 *   card's own box and its face's, on every render, on a resize of any box
 *   from the control up to the face, on a scroll, on a resize of the window
 *   and on a change of either attribute below. The place is the layout's
 *   (`laidOut`), so the control's own press, which shrinks it a little while it
 *   is held (`Btn`), moves nothing. Any change starts the time
 *   over, so what moved it does not matter: a list that opened over it inside
 *   a card at its full height, a scroll by a wheel, a key or a script, a page,
 *   a line that came or went. While an element around the card carries
 *   `AWAY_ATTR` (the card is held out of view), or its surface moves to a new
 *   size (`MOVING_ATTR`), the time does not run; it starts whole after that.
 * - `press(act)` is the click handler of such a control. It looks at the
 *   places again first, so a press in the same frame as a change is refused,
 *   and so is one after a move nothing reported: the shell placing the window
 *   again (`setBounds`) fires no resize and renders nothing. That look starts
 *   the time over, but changes nothing on screen: the control the person just
 *   pressed keeps its look, so the refused press never reads as a press
 *   that went through and waits. `armed` is the answer for drawing.
 * - A control that is cut off takes no press and comes into view: only one all
 *   of which showed for the time does, or, larger than its room, filled it.
 * - A press, a held Space too, counts from where it went down: a place that changed while it was
 *   held refuses it, however late it comes up.
 * - The second click of a double-click never commits, whatever time the
 *   system gives the two: it neither answers what the first click brought
 *   there nor answers twice. A person who goes on clicking one control that
 *   turned both away gets through with the next, if the first was on it too.
 * - `beside(act)` is the click handler of an answer that waits for nothing
 *   (Deny, Dismiss). It takes every click but the rest of a double-click that
 *   began on a committing control: an answer that did not go through brings a
 *   line that can move this one under the pointer, and the second click on
 *   Allow is no Deny.
 * - `ready(control)` is the same look for a key (Enter in the custom answer),
 *   the part of *control* in view included.
 * - `ArmFade` draws a control whose time runs at 45 % opacity and fades it in over the
 *   arm's time; under reduced motion it holds at 45 % and then shows in full.
 *
 * - A click that brings the keys to the panel's window counts for nothing on the page, but on a
 *   card that asks where the pointer is (*pointerAt*: an approval, a question) once
 *   `firstClickCounts`: the card was in sight as it is for longer than `IN_SIGHT_MS`, and the
 *   pointer came onto it since. The same looks that start the arm's time over start this one, and
 *   so does a change of any word on the card and a move of anything on it that takes a press, a
 *   choice too. The page is not told of a pointer that was there
 *   as the card came, so the app says where it is. A pointer that goes to a card the panel still
 *   grows to came onto it, if it set out from where the card never was.
 *
 * - `turn`: a card of several pages passes its page. A page that turned starts
 *   the time over, and `carried()` says of the card's other presses (a choice
 *   under the pointer that turned the page) whether their run of clicks began
 *   on another page.
 *
 * A control under the arm keeps its focus and stays in the tab order: it is
 * `aria-disabled` while the drawn time runs, never `disabled`.
 */
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type MouseEvent as ReactMouseEvent, type ReactNode } from 'react'
import { motion, useAnimationControls } from 'framer-motion'
import { useReducedMotion } from '../hooks/useReducedMotion'

/** How long, in ms, a card's committing controls (Allow, Allow once, Allow
 *  for this session, Submit, Next, a grant's Allow) take no press after one
 *  appears, moves, comes into view or changes what it does. */
export const ARM_MS = 500

/** How long, in ms, a card has to be in sight as it is before the click that brings the panel its
 *  keys counts on it (`firstClickCounts`). */
export const IN_SIGHT_MS = 1_000

/** The attribute an element around a card carries while the card is held out
 *  of view: the desktop agent surface sets it on a face that waits out of
 *  view (`DesktopAgentSurface`). */
export const AWAY_ATTR = 'data-away'
/** Set to `true` on the panel's surface while it moves to a new size, which
 *  clips the face it grows to: the time waits until it ended. */
export const MOVING_ATTR = 'data-morphing'

/** Marks a control whose press commits an answer, to spread on it. */
export const COMMITS = { 'data-commits': '' } as const
const COMMITS_SELECTOR = '[data-commits]'
/** The face a card is on, as the desktop agent surface marks it
 *  (`DesktopAgentSurface`); a card elsewhere counts its parent. */
const FACE_SELECTOR = '[data-desktop-agent-face]'
const faceOf = (card: HTMLElement) => card.closest(FACE_SELECTOR) ?? card.parentElement

export interface PressArm {
  /** For the card's root element. */
  ref: (el: HTMLElement | null) => void
  /** The click handler of a `COMMITS` control: *act* runs only when a press
   *  may commit now. */
  press: (act: () => void) => (e: ReactMouseEvent<HTMLElement>) => void
  /** The click handler of an answer beside them that takes a press at once, but
   *  for the rest of a double-click that began on one of them, on another page or before the card. */
  beside: (act: () => void) => (e: ReactMouseEvent<HTMLElement>) => void
  /** Whether a key pressed in *control* may commit now. A control that is cut
   *  off comes into view, which starts the time over. */
  ready: (control?: HTMLElement) => boolean
  /** The same, as of this render. */
  armed: boolean
  /** A click of a run of clicks (a double-click, however slow: the system
   *  counts it) that began on another page, or before the card came. */
  carried: (e: ReactMouseEvent) => boolean
  /** Counts the starts of the time, so a fade can start over with it. */
  round: number
  /** The time waits to start: the card is out of view, or its surface moves. */
  held: boolean
}

/** The opacity of a control whose time still runs. */
export const ARMING_OPACITY = 0.45

/** A place on the page, in CSS pixels. */
export type PointerAt = () => Promise<{ x: number; y: number } | null>

/** What each card that counts first clicks says of one now, by its root. */
const firstClicks = new WeakMap<Element, (when: number) => boolean>()

/** Whether the click at this place that brings the panel its keys does what any click does: the
 *  card there was in sight as it is for longer than `IN_SIGHT_MS` as it was pressed (*when*, by
 *  `Date.now()`), and the pointer came onto it since. No on anything that is no such card, a still
 *  copy of one included. */
export function firstClickCounts(x: number, y: number, when: number): boolean {
  for (let el = document.elementFromPoint(x, y); el; el = el.parentElement) {
    const counts = firstClicks.get(el)
    if (counts) return counts(when)
  }
  return false
}

const boxOf = (el: Element) => {
  const r = el.getBoundingClientRect()
  return [r.left, r.top, r.right, r.bottom] as const
}
const isOn = (el: Element, { x, y }: { x: number; y: number }) => {
  const [left, top, right, bottom] = boxOf(el)
  return x >= left && x < right && y >= top && y < bottom
}

/** *el*'s box as laid out: its parent's on the screen, then its own place and
 *  size in it. A move of the card, a scroll or a new line changes it; a
 *  transform of *el* itself, as a button's shrink while it is held down, does
 *  not. */
function laidOut(el: HTMLElement) {
  const parent = el.parentElement as HTMLElement
  const [x, y] = boxOf(parent)
  const inside = el.offsetParent === parent
  const left = x - parent.scrollLeft + el.offsetLeft + (inside ? parent.clientLeft : -parent.offsetLeft)
  const top = y - parent.scrollTop + el.offsetTop + (inside ? parent.clientTop : -parent.offsetTop)
  return [left, top, left + el.offsetWidth, top + el.offsetHeight] as const
}

/** The part of *el* that shows inside *card*'s boxes and its face, and whether
 *  that is all of it, to a pixel and half of what a held button shrinks by
 *  (`SHRINK`): a press scrolls it into view at the size it is drawn then, so once
 *  let go a tall one stands that much out of view. An *el* larger than its room, the smallest
 *  of those boxes, never shows in full: it counts once it fills that room. */
const SHRINK = 0.03
function inView(el: HTMLElement, face: Element | null) {
  const own = laidOut(el)
  let [left, top, right, bottom] = own
  let width = right - left
  let height = bottom - top
  for (let box = el.parentElement; box; box = box === face ? null : box.parentElement) {
    if (getComputedStyle(box).overflowY === 'visible') continue
    const [l, t, r, b] = boxOf(box)
    left = Math.max(left, l)
    top = Math.max(top, t)
    right = Math.min(right, r)
    bottom = Math.min(bottom, b)
    width = Math.min(width, r - l)
    height = Math.min(height, b - t)
  }
  return {
    part: right > left && bottom > top ? [left, top, right, bottom].join() : 'out',
    whole: right - left >= width - 1 && bottom - top >= height - 1 - (own[3] - own[1]) * SHRINK / 2,
  }
}

/** Everything a press on *card* depends on: each committing control's place
 *  and the part in view, its words, the card's box and its face's, and the
 *  window's place on the screen. */
function placesOf(card: HTMLElement): string {
  const face = faceOf(card)
  const controls = [...card.querySelectorAll<HTMLElement>(COMMITS_SELECTOR)]
  return [
    window.screenX, window.screenY, boxOf(card).join(), face ? boxOf(face).join() : '',
    ...controls.map(el => [laidOut(el).join(), inView(el, face).part, el.textContent].join('|')),
  ].join('\n')
}

/** The boxes of *card* and of all on it that takes a press, a choice that scrolls included. */
const spotOf = (card: HTMLElement) => [boxOf(card), ...[...card.querySelectorAll<HTMLElement>('button, input, textarea, summary, a')].map(laidOut)].flat()
/** Whether all of it moved alike, to half a pixel. */
const slid = (was: number[], now: number[]) => was.length === now.length && now.every((v, i) => Math.abs(v - was[i] - now[i % 2] + was[i % 2]) < 0.5)

export function usePressArm(turn = 0, pointerAt?: PointerAt): PressArm {
  const node = useRef<HTMLElement | null>(null)
  const [el, setEl] = useState<HTMLElement | null>(null)
  const readyNow = useRef(false)
  const [armed, setArmed] = useState(false)
  const [round, setRound] = useState(0)
  const [held, setHeld] = useState(false)
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const places = useRef<string | null>(null)
  const away = useRef(false)
  const page = useRef(turn)
  /** The boxes whose resize can move a control, each watched once. */
  const watch = useRef<((el: Element) => void) | null>(null)
  /** The run of clicks under way: the control its first press was on, the page
   *  it was on (null before this card came), and whether one committed. */
  const clicks = useRef<{ on: Element | null; page: number | null; done: boolean }>({ on: null, page: null, done: false })
  /** Counts the starts of the time, a press's quiet look included. */
  const starts = useRef(0)
  /** That count as the press under way went down, or -1 while the time ran. */
  const wentDown = useRef<number | null>(null)
  /** The click that comes now is the release of a Space the time started over under. */
  const lateSpace = useRef(false)
  /** The window's place and the card's words, its spot (none once it went), whether it is held out
   *  of view, and when any of this, a place or the surface's move changed last. */
  const words = useRef('')
  const spot = useRef<number[]>([])
  const gone = useRef(false)
  const since = useRef(0)
  /** The card stood still for `ARM_MS` since it came into view. */
  const stood = useRef(false)
  /** The card as it shows now: where the pointer was last seen off the card since it does, so that it
   *  came onto it if it is there, and whether the app is asked now. */
  const sight = useRef<{ from: { x: number; y: number } | null; asked: boolean }>({ from: null, asked: false })
  const where = useRef(pointerAt)
  where.current = pointerAt

  /** An event can name a place the pointer has left, so only the app's word counts. One such place
   *  is enough for a card that stands still. The card is its whole box, a clear corner too: at
   *  worst the person clicks twice. */
  const askPointer = useCallback(() => {
    const now = sight.current
    if (!where.current || gone.current || now.asked || (now.from && stood.current)) return
    now.asked = true
    void where.current().catch(() => null).then(at => {
      now.asked = false
      if (at && node.current && !isOn(node.current, at)) now.from = at
    })
  }, [])

  /** Looks at the places, and starts the time over when one changed. *quiet*:
   *  the look is a press's, so the drawing stays as it was. */
  const check = useCallback((quiet = false) => {
    const at = node.current
    if (!at) return
    for (const control of at.querySelectorAll(COMMITS_SELECTOR)) {
      for (let box: Element | null = control; box && box !== at; box = box.parentElement) watch.current?.(box)
    }
    const nowGone = Boolean(at.closest(`[${AWAY_ATTR}]`))
    const nowAway = nowGone || Boolean(at.closest(`[${MOVING_ATTR}="true"]`))
    const now = placesOf(at)
    const says = `${window.screenX},${window.screenY} ${at.textContent}`
    const nowSpot = spotOf(at)
    const same = now === places.current && nowAway === away.current
    const turned = says !== words.current || nowGone !== gone.current
    const stirred = turned || nowSpot.join() !== spot.current.join()
    if (!same || stirred) since.current = performance.now()
    if (stirred) {
      // The panel that grows to a card slides it, with all on it: a pointer last seen off both places
      // went to it by itself.
      const { from } = sight.current
      const goes = from && !turned && !stood.current && slid(spot.current, nowSpot) && !isOn(at, from)
      words.current = says
      spot.current = nowSpot
      gone.current = nowGone
      sight.current = { from: goes ? from : null, asked: false }
      askPointer()
    }
    if (nowGone) stood.current = false
    if (same) return
    places.current = now
    away.current = nowAway
    clearTimeout(timer.current)
    readyNow.current = false
    starts.current += 1
    if (!quiet) {
      setArmed(false)
      setHeld(nowAway)
      setRound(n => n + 1)
    }
    if (nowAway) return
    timer.current = setTimeout(() => {
      // A window on its way says where it is late: the time runs once it is there.
      if (placesOf(at) !== places.current) {
        check()
        return
      }
      readyNow.current = true
      stood.current = true
      setArmed(true)
    }, ARM_MS)
  }, [askPointer])

  // A render can move a control, bring one or change its words.
  useLayoutEffect(() => {
    if (page.current !== turn) {
      page.current = turn
      places.current = null
    }
    check()
  })

  useEffect(() => {
    if (!el) return
    const look = () => check()
    const resized = typeof ResizeObserver === 'function' ? new ResizeObserver(look) : null
    const seen = new WeakSet<Element>()
    watch.current = box => {
      if (seen.has(box)) return
      seen.add(box)
      resized?.observe(box)
    }
    watch.current(el)
    const face = faceOf(el)
    if (face) watch.current(face)
    check()
    const held = typeof MutationObserver === 'function' ? new MutationObserver(look) : null
    held?.observe(document.documentElement, { attributes: true, attributeFilter: [AWAY_ATTR, MOVING_ATTR], subtree: true })
    // The first press of a run of clicks says where all of it began.
    const began = (e: MouseEvent) => {
      if (e.detail > 1) return
      clicks.current = { on: e.target instanceof Element ? e.target.closest(COMMITS_SELECTOR) : null, page: page.current, done: false }
    }
    // The pointer's own event: a touch sends its mousedown only as it comes up.
    const down = () => { wentDown.current = readyNow.current ? starts.current : -1 }
    // The pointer went off the card, or out of the window.
    const moved = (e: PointerEvent) => {
      const to = e.type === 'pointerout' ? e.relatedTarget : e.target
      if (!(to instanceof Node) || !el.contains(to)) askPointer()
    }
    window.addEventListener('resize', look)
    document.addEventListener('scroll', look, true)
    document.addEventListener('pointermove', moved, true)
    document.addEventListener('pointerout', moved, true)
    window.addEventListener('mousedown', began, true)
    window.addEventListener('pointerdown', down, true)
    // A key held down is one press: its repeats press no button of the card,
    // which the first may have turned to another page. Space presses as it comes
    // up, so one that goes down on a committing control while the time runs is
    // called off here. Every other key, Tab and the arrows, repeats as it does.
    // One that goes down in time counts from there, as a pointer's press does: the
    // click of its release is refused when the time started over meanwhile. The
    // release itself goes on, or the button would keep its pressed look. A click
    // with no key before it, as a screen reader makes, has no such start.
    let spaceDown: number | null = null
    const released = (e: KeyboardEvent) => {
      if (e.key !== ' ' || spaceDown === null) return
      check(true)
      lateSpace.current = spaceDown !== starts.current
      spaceDown = null
      // The browser clicks before any timer; a release that clicks nothing leaves no mark.
      setTimeout(() => { lateSpace.current = false })
    }
    const keyed = (e: KeyboardEvent) => {
      if (e.key === ' ' && !e.repeat) spaceDown = e.target instanceof Element && e.target.matches(COMMITS_SELECTOR) ? starts.current : null
      if ((e.key !== 'Enter' && e.key !== ' ') || !(e.target instanceof HTMLButtonElement)) return
      if (e.repeat || (e.key === ' ' && !readyNow.current && e.target.matches(COMMITS_SELECTOR))) e.preventDefault()
    }
    el.addEventListener('keydown', keyed)
    el.addEventListener('keyup', released)
    return () => {
      watch.current = null
      resized?.disconnect()
      held?.disconnect()
      window.removeEventListener('resize', look)
      document.removeEventListener('scroll', look, true)
      document.removeEventListener('pointermove', moved, true)
      document.removeEventListener('pointerout', moved, true)
      window.removeEventListener('mousedown', began, true)
      window.removeEventListener('pointerdown', down, true)
      el.removeEventListener('keydown', keyed)
      el.removeEventListener('keyup', released)
    }
  }, [el, check, askPointer])

  // Strict Mode runs this and then every effect again on the same card, so the
  // places are forgotten with the time: the check that follows starts it over.
  useEffect(() => () => {
    clearTimeout(timer.current)
    places.current = null
  }, [])

  const counts = useCallback((when: number) => {
    check(true)
    const ago = Math.max(0, Date.now() - when)
    return readyNow.current && sight.current.from !== null && performance.now() - ago - since.current > IN_SIGHT_MS
  }, [check])
  const ref = useCallback((at: HTMLElement | null) => {
    node.current = at
    // A card that comes back counts as one that appears.
    if (at) firstClicks.set(at, counts)
    else {
      places.current = null
      spot.current = []
    }
    setEl(at)
  }, [counts])
  const ready = useCallback((control?: HTMLElement) => {
    check(true)
    if (!readyNow.current) return false
    // The time ran with every place still, so a control all of which shows now
    // showed for all of it. One cut off takes no press, but comes into view.
    if (!control || !node.current || inView(control, faceOf(node.current)).whole) return true
    control.scrollIntoView?.({ block: 'nearest' })
    return false
  }, [check])
  const press = useCallback((act: () => void) => (e: ReactMouseEvent<HTMLElement>) => {
    if (!ready(e.currentTarget)) return
    if (e.detail === 0 && lateSpace.current) return
    // Begun while the time ran, or before it last started over: refused.
    if (e.detail > 0 && wentDown.current !== null && wentDown.current !== starts.current) return
    if (e.detail === 2 || (e.detail > 2 && (clicks.current.on !== e.currentTarget || clicks.current.done))) return
    clicks.current.done = true
    act()
  }, [ready])
  const carried = useCallback((e: ReactMouseEvent) => e.detail > 1 && clicks.current.page !== page.current, [])
  const beside = useCallback((act: () => void) => (e: ReactMouseEvent<HTMLElement>) => {
    if (!carried(e) && (e.detail < 2 || clicks.current.on === null)) act()
  }, [carried])
  return { ref, press, beside, ready, carried, armed, round, held }
}

/** Fades the controls under *arm* in over its time. Decorative: the
 *  controls' own `aria-disabled` says they take no press yet. */
export function ArmFade({ arm, className = '', children }: { arm: PressArm; className?: string; children: ReactNode }) {
  const still = useReducedMotion()
  const controls = useAnimationControls()
  const { armed, round, held } = arm
  useEffect(() => {
    if (armed) {
      controls.set({ opacity: 1 })
      return
    }
    controls.set({ opacity: ARMING_OPACITY })
    if (!still && !held) void controls.start({ opacity: 1, transition: { duration: ARM_MS / 1000, ease: 'linear' } })
  }, [armed, round, held, still, controls])
  return (
    <motion.span
      className={`inline-flex shrink-0 ${className}`}
      initial={{ opacity: armed ? 1 : ARMING_OPACITY }}
      animate={controls}
      data-armed={armed ? 'true' : 'false'}
    >
      {children}
    </motion.span>
  )
}
