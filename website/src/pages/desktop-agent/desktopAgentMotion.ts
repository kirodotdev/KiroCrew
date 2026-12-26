/**
 * The desktop agent panel's lasting motion (the ring, the working ghost's
 * bob, the kept-words line), the surface's one motion for
 * a change (`FACE_CHANGE`) and a summons' one-shot way in
 * (`useSummonEntrance`), played with Framer Motion's `useAnimate`. Each
 * play starts when what it plays changes, and it stops when that changes
 * again or its element leaves, so no loop outlives the element it moves.
 */
import { useEffect } from 'react'
import { useAnimate, type AnimationOptions, type AnimationScope, type DOMKeyframesDefinition } from 'framer-motion'

/** One value's motion: *frames* played with *options* on the scope's
 *  element, or on the first element inside it that *part* selects. */
export interface MotionPlay {
  part?: string
  frames: DOMKeyframesDefinition
  options: AnimationOptions
}

/** Options that set a value at once: where a state does not move it. */
export const SET_AT_ONCE: AnimationOptions = { duration: 0 }

/** The one motion of a change on the panel's surface (`DesktopAgentSurface`):
 *  the surface's size, the fade out of what it showed, the fade in of what it
 *  shows, and the surface's own way back from an ending's fade take this same
 *  time and easing, so the edge and the content it holds move together. It
 *  eases out without overshoot, so the surface never draws past the room the
 *  window made for it. */
export const FACE_CHANGE: AnimationOptions = { duration: 0.32, ease: [0.32, 0.72, 0, 1] }

/** Plays `plan(arg)` on the returned scope's element each time *arg*
 *  changes, and stops it when *arg* changes again or the element leaves.
 *  *plan* is a module-level function, so it stays the same across renders. */
export function useMotionPlays<T extends Element, A>(plan: (arg: A) => readonly MotionPlay[], arg: A): AnimationScope<T> {
  const [scope, animate] = useAnimate<T>()
  useEffect(() => {
    const root = scope.current
    if (!root) return
    const runs = plan(arg).flatMap(({ part, frames, options }) => {
      const el = part ? root.querySelector(part) : root
      return el ? [animate(el, frames, options)] : []
    })
    return () => { for (const run of runs) run.stop() }
  }, [plan, arg, scope, animate])
  return scope
}

/** A summons' way in: the orb comes 6 pt down from under the menu bar and
 *  grows from .6 of its size, about its center, in 180 ms. */
export const SUMMON_DROP_PT = 6
export const SUMMON_FROM_SCALE = 0.6
export const SUMMON_S = 0.18
const SUMMON_EASE: [number, number, number, number] = [0.16, 1, 0.3, 1]

/** The plays for summons number *n*: the way in for a summons, or, for 0
 *  (none yet, or reduced motion), the still form, in place at full size. */
export function summonPlays(n: number): MotionPlay[] {
  if (n <= 0) return [{ frames: { y: 0, scale: 1 }, options: SET_AT_ONCE }]
  return [{ frames: { y: [-SUMMON_DROP_PT, 0], scale: [SUMMON_FROM_SCALE, 1] }, options: { duration: SUMMON_S, ease: SUMMON_EASE } }]
}

/** Plays the way in on the returned scope's element once each time
 *  *summons* counts up. Under reduced motion (*still*) the element stays in
 *  its still form. It turns about the element's own transform origin. */
export function useSummonEntrance<T extends Element>(summons: number, still: boolean): AnimationScope<T> {
  return useMotionPlays<T, number>(summonPlays, still ? 0 : summons)
}
