/**
 * How a card opens and closes, and the whole tray goes to its icon and back: as the sidebar does (the owner's ask, 12-26), on a phone as its drawer opens and
 * closes at a tap (`useDrawerSwipe`), on a computer as its sidebar (`sidebarMotion`). Everything of one open or
 * close goes on this one curve and gets there together: its place, its size, its words and the dimmed page.
 */
import { cubicBezier } from 'framer-motion'
import { SETTLE_EASE, gestureSettle, tapSettle } from '../../hooks/useDrawerSwipe'
import { SIDEBAR_EASE, SIDEBAR_MS } from '../../utils/sidebarMotion'
import { PHONE_SWITCH_MS, type Bezier } from './constants'

export interface Pace {
  ms: number
  ease: Bezier
  /** The curve, for a frame drawn by hand. */
  curve: (u: number) => number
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
/** *p*'s curve as CSS writes it. */
export const cssEase = (p: Pace) => `cubic-bezier(${p.ease.join(', ')})`
