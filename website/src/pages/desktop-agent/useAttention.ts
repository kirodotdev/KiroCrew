/**
 * Whether the person attends to the desktop agent's panel. The one ruling
 * between its two looks: attended, it shows the face of its state
 * (`useIslandView`); else it is one round icon.
 *
 * They attend while
 * - the pointer is over it: from REVEAL_IN_MS after it came until
 *   REVEAL_OUT_MS after it left. A touch is a press, never a hover;
 * - they hold it (*held*): a summons for the field, a press that opens the
 *   icon or the run, a focus they moved with Tab, or a field they press or type in. A
 *   press on a button holds nothing, so the panel closes behind a pointer that
 *   pressed Stop and left; nor does a focus a program gives (`focusIsCarried`)
 *   or one the window gives back (`focusIsReturned`). It is let go as the keys
 *   leave the window, and as a request goes on its way, whose run the icon then
 *   shows.
 *
 * Out of view nobody attends: a pointer or a focus counts anew once the panel
 * is back. The browser then tells of a pointer where it last knew one, though that
 * one can be far away by now and never leaves, so only another place counts. A summons for the field that comes meanwhile holds at once, so the
 * field is there for the first words typed while the window still opens. The
 * hook only listens. It never moves the focus and never asks the shell for the
 * keys, so the app in front keeps them.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type FocusEvent, type PointerEvent } from 'react'
import { focusIsCarried, focusIsReturned } from '../../lib/quietFocusReturn'

/** How long the pointer stays on the panel before it shows its face. */
export const REVEAL_IN_MS = 120
/** How long the face stays once the pointer left it. */
export const REVEAL_OUT_MS = 450
/** How long a summons waits for the keys: one that never gets them asked for
 *  the panel only, not for the field. Past the 2 s in which the shell decides
 *  who gets the keys. */
export const KEYS_WAIT_MS = 2_500
/** How long the window may be without the keys before they count as gone: a Tab
 *  past the last stop takes them out of the page, and the shell brings them
 *  back to the first in a later task. */
export const KEYS_BACK_MS = 100

type Timer = ReturnType<typeof setTimeout>
const place = (e: { clientX: number; clientY: number }) => `${e.clientX},${e.clientY}`

export interface Attention {
  attended: boolean
  /** The pointer is on the panel. */
  over: boolean
  /** The person asked for the panel or has the keys in it: more than a hover. */
  held: boolean
  hold: () => void
  /** Ends the holding: a pointer on the panel still counts. */
  letGo: () => void
  /** For the element around the surface. */
  handlers: {
    onPointerEnter: (e: PointerEvent<HTMLElement>) => void
    onPointerMove: (e: PointerEvent<HTMLElement>) => void
    onPointerLeave: () => void
    onFocus: (e: FocusEvent<HTMLElement>) => void
  }
}

export interface AttentionInputs {
  /** The panel is on a screen the person can see. */
  inView: boolean
  /** Counts the summons (`DesktopAgentPanel.summons`). */
  summons: number
  /** A summons now is for the field, not for the microphone. */
  typing: boolean
  /** A run is live, a send on its way included, or a request waits for its turn. */
  live: boolean
  /** A pointer over the icon shows its face. Not where that would bring a
   *  button under it: there a press does. */
  hovers: boolean
}

export function useAttention({ inView, summons, typing, live, hovers }: AttentionInputs): Attention {
  const [over, setOver] = useState(false)
  const [held, setHeld] = useState(false)
  const [seen, setSeen] = useState({ summons, live, inView })
  // In the render each comes in, so the face and its field are what it commits.
  if (seen.summons !== summons || seen.live !== live || seen.inView !== inView) {
    setSeen({ summons, live, inView })
    if (!inView) setOver(false)
    // The shell sends a summons before it says that the panel shows.
    if (seen.summons !== summons) setHeld(typing)
    else if (seen.live !== live ? live : !inView) setHeld(false)
  }

  const timer = useRef<Timer | null>(null)
  const inside = useRef(false)
  const pressing = useRef(false)
  /** Where the page last heard of the pointer, and where that was as the panel went out of view. */
  const at = useRef('')
  const old = useRef('')
  /** The person's last input was a Tab, so the focus that comes is theirs. */
  const tabbed = useRef(false)
  const wait = useCallback((then: (() => void) | null, ms = 0) => {
    if (timer.current !== null) clearTimeout(timer.current)
    timer.current = then && setTimeout(() => { timer.current = null; then() }, ms)
  }, [])
  useLayoutEffect(() => {
    if (inView) return
    inside.current = false
    old.current = at.current
    // Its end can go to what covers the panel.
    pressing.current = false
    wait(null)
  }, [inView, wait])
  useEffect(() => () => wait(null), [wait])
  // A press in a field, or a key in it, is the person's own. A focus alone is
  // not, since a field takes it as it comes back, and Enter sends, which lets
  // go. No face comes under a button held down: what was pressed takes its
  // click.
  useEffect(() => {
    const move = (e: globalThis.PointerEvent) => { at.current = place(e) }
    const own = (e: Event) => {
      const key = e instanceof KeyboardEvent ? e.key : ''
      tabbed.current = key === 'Tab'
      if (key === 'Enter') return
      if (e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement) setHeld(true)
    }
    const down = (e: Event) => {
      own(e)
      if (!inside.current) return
      pressing.current = true
      wait(null)
    }
    const up = () => {
      if (!pressing.current) return
      pressing.current = false
      if (inside.current) wait(() => setOver(true))
    }
    window.addEventListener('pointermove', move, true)
    window.addEventListener('keydown', own, true)
    window.addEventListener('pointerdown', down, true)
    window.addEventListener('pointerup', up, true)
    window.addEventListener('pointercancel', up, true)
    return () => {
      window.removeEventListener('pointermove', move, true)
      window.removeEventListener('keydown', own, true)
      window.removeEventListener('pointerdown', down, true)
      window.removeEventListener('pointerup', up, true)
      window.removeEventListener('pointercancel', up, true)
    }
  }, [wait])

  useEffect(() => {
    if (!held) return
    const letGo = () => setHeld(false)
    let keys = setTimeout(() => { if (!document.hasFocus()) letGo() }, KEYS_WAIT_MS)
    const gone = () => { clearTimeout(keys); keys = setTimeout(letGo, KEYS_BACK_MS) }
    const back = () => clearTimeout(keys)
    window.addEventListener('blur', gone)
    window.addEventListener('focus', back)
    return () => { clearTimeout(keys); window.removeEventListener('blur', gone); window.removeEventListener('focus', back) }
  }, [held])

  const hold = useCallback(() => setHeld(true), [])
  const letGo = useCallback(() => setHeld(false), [])
  const handlers = useMemo(() => {
    // A move counts as well as an entry, for a panel that came under a pointer.
    const on = (e: PointerEvent<HTMLElement>) => {
      if (!inView || e.pointerType === 'touch' || inside.current || place(e) === old.current) return
      old.current = ''
      inside.current = true
      wait(pressing.current ? null : () => setOver(true), REVEAL_IN_MS)
    }
    return {
      onPointerEnter: on,
      onPointerMove: on,
      onPointerLeave: () => {
        if (!inside.current) return
        inside.current = false
        wait(() => setOver(false), REVEAL_OUT_MS)
      },
      onFocus: (e: FocusEvent<HTMLElement>) => {
        if (!inView || focusIsCarried(e.target) || focusIsReturned(e.target)) return
        if (tabbed.current) setHeld(true)
      },
    }
  }, [inView, wait])

  return { attended: (over && hovers) || held, over, held, hold, letGo, handlers }
}
