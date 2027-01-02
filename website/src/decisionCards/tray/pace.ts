/**
 * How a card opens and closes, and the whole tray goes to its icon and back: as the sidebar does (the owner's ask, 12-26), on a phone as its drawer opens and
 * closes at a tap (`useDrawerSwipe`), on a computer as its sidebar (`sidebarMotion`). Everything of one open or
 * close goes on this one curve and gets there together: its place, its size, its words and the dimmed page.
 */
import { cubicBezier } from 'framer-motion'
import { SETTLE_EASE, gestureSettle, tapSettle } from '../../hooks/useDrawerSwipe'
import { KEYBOARD_RATE, TURN_WAIT_MS } from '../../hooks/useKeyboardChatViewport'
import { Descent, easing, springAt, springVelocity, turnedOver, type Spring } from '../../utils/keyboardSpring'
import { SIDEBAR_EASE, SIDEBAR_MS } from '../../utils/sidebarMotion'
import { PHONE_SWITCH_MS, type Bezier } from './constants'

export interface Pace {
  ms: number
  ease: Bezier
  /** The curve, for a frame drawn by hand. */
  curve: (u: number) => number
  /** It sets off this many ms from now. */
  wait?: number
  /** How fast what goes on it rises as last drawn, in px per second. */
  rises?: () => number
  /** Its field was tapped again on the way down: it stays where it was last drawn until the keyboard turns round. */
  stay?: () => void
  /** On its way up, or about to set off *t* ms from its start: the keyboard is *sooner* ms ahead of what it was taken for. All that goes on this pace goes over to that. */
  retime?: (t: number, sooner: number) => void
}
export type PaceOf = (opens: boolean) => Pace

const of = (ms: number, ease: Bezier): Pace => ({ ms, ease, curve: cubicBezier(...ease) })
const drawer = (opens: boolean) => { const { ease, secs } = tapSettle(opens); return of(secs * 1000, ease) }
const computer = of(SIDEBAR_MS, SIDEBAR_EASE), comes = drawer(true), goes = drawer(false)

export const computerPace: PaceOf = () => computer
export const phonePace: PaceOf = opens => (opens ? comes : goes)
const slides = of(PHONE_SWITCH_MS, SETTLE_EASE)
/** From an open card to another one: on the sidebar's curve of the same page (owner, 12-27). */
export const switchPace = (narrow: boolean): Pace => (narrow ? slides : computer)
/** A phone's row let go *px* from its place, moving at *v* px per ms: as the drawer takes a finger's speed (`gestureSettle`), and never slower than at a key. */
export const letGoPace = (px: number, v: number): Pace => ({ ...slides, ms: Math.min(PHONE_SWITCH_MS, gestureSettle(0, px, v).secs * 1000) })
/** The phone's keyboard comes and goes on a spring that never overshoots (`keyboardSpring`): what stands on it goes on the same one, `easing` up from under the page. */
const KEYBOARD_MS = 400
/** Its way down has time left for a page the phone stopped drawing as it set off (`Descent`), and for one stop on the way, after which it takes *KEYBOARD_ENDS_MS* at most. */
const KEYBOARD_GOES_MS = 600
const KEYBOARD_ENDS_MS = 200
// The last frame that anything on a `keyboardPace` was drawn in.
let frame = 0
/** A clock that draws on a `keyboardPace` tells of its frame first, by the browser's time for it (*at*): whichever clock is first in a frame, all that is drawn in it is in one place. */
export const drawsFrame = (at: number): void => { frame = at }
/**
 * What goes *px* with it, *wait* ms from now. The keyboard goes *below* px more, under the page: on its way *up* that comes first, and on its way
 * down last. One that turns round on its way sets off at the speed it *rises* at; one from rest first stays where it is until the page is *back*, for *still* ms at most (`Descent`). A way down is one motion's own: it goes by the frames it was asked for, one step for all that is drawn or read in a frame.
 */
export const keyboardPace = (up: boolean, px = 1, below = 0, wait = 0, rises = 0, still = 0, back?: () => boolean): Pace => {
  const far = Math.max(1, px)
  if (!up) {
    const way = new Descent(0, far, rises, below, KEYBOARD_RATE, still, back)
    // It is made between two frames, or after one was drawn: until the next one it is where it was.
    let t = 0, stepped = frame
    const curve = (u: number) => {
      t = u * KEYBOARD_GOES_MS
      if (frame !== stepped) {
        way.at(t)
        stepped = frame
      }
      return u >= 1 ? 1 : 1 - way.last / far
    }
    return { ms: KEYBOARD_GOES_MS, ease: comes.ease, curve, wait, rises: () => way.velocity(t), stay: () => way.stay(Math.min(t + TURN_WAIT_MS, KEYBOARD_GOES_MS - KEYBOARD_ENDS_MS)) }
  }
  const spring: Spring = { from: -below, to: far, velocity: rises, rate: KEYBOARD_RATE }
  // From below the page it is an iPhone's, timed as the chat's own box is.
  const eased = easing(at => -springAt(spring, at)), goes = below ? (at: number) => -eased(at) : (at: number) => springAt(spring, at)
  let t = 0, way = goes, speed = below ? (at: number) => (goes(at + 0.5) - goes(at)) * 2000 : (at: number) => springVelocity(spring, at)
  const curve = (u: number) => {
    t = u * KEYBOARD_MS
    const over = way(t)
    return u >= 1 ? 1 : (below ? Math.max(0, over) : over) / far
  }
  const retime: Pace['retime'] = (from: number, sooner: number) => {
    const was = way, over = turnedOver(ms => -was(from + ms), ms => -goes(from + ms + sooner))
    way = at => (at < from ? was(at) : -over(at - from))
    speed = at => (way(at + 0.5) - way(at)) * 2000
  }
  return { ms: KEYBOARD_MS, ease: comes.ease, curve, wait, rises: () => speed(t), retime }
}
/** *p*'s curve as CSS writes it. */
export const cssEase = (p: Pace) => `cubic-bezier(${p.ease.join(', ')})`
