/**
 * When the desktop agent's working face reveals its newest step (`Mark` in
 * `DesktopAgentOrb.tsx`), and the orb at rest its close button (`RestOrb`): REVEAL_IN_MS after the pointer comes onto the face,
 * until REVEAL_OUT_MS after it leaves, and while the keyboard's focus is
 * inside the face.
 *
 * - A focus reveals only when the Tab key moved it there and it shows as a
 *   keyboard focus (`:focus-visible`). A Tab that takes the focus out of the
 *   page moves it as well: the shell brings it back to the other end, the
 *   first stop or the last. A press that focuses a control, and a focus a
 *   program gives (the orb taking the keys when the field leaves), reveal
 *   nothing. Focus that leaves the face hides it at once. At rest (*anyFocus*)
 *   every focus reveals: the panel then has the keyboard, however it came.
 * - A touch is a press, never a hover.
 * - A face that cannot reveal (`enabled` false) forgets the pointer and the
 *   focus, so it reveals again only on a new hover or a new Tab.
 *
 * The hook only listens. It never moves the focus and never asks the shell
 * for the keys, so the app in front keeps them.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type FocusEvent, type PointerEvent } from 'react'

/** How long the pointer stays on the face before it reveals. */
export const REVEAL_IN_MS = 120
/** How long the reveal stays once the pointer left the face. */
export const REVEAL_OUT_MS = 450

type Timer = ReturnType<typeof setTimeout>

/** Whether *el* shows a keyboard focus. A browser that cannot tell counts it:
 *  the Tab key moved the focus there. */
function focusVisible(el: EventTarget | null): boolean {
  if (!(el instanceof Element)) return false
  try {
    return el.matches(':focus-visible')
  } catch {
    return true
  }
}

/** The handlers for the element around the face. */
export interface OrbRevealHandlers {
  onPointerEnter: (e: PointerEvent<HTMLElement>) => void
  onPointerMove: (e: PointerEvent<HTMLElement>) => void
  onPointerLeave: (e: PointerEvent<HTMLElement>) => void
  onFocus: (e: FocusEvent<HTMLElement>) => void
  onBlur: (e: FocusEvent<HTMLElement>) => void
}

export interface OrbReveal {
  /** The face shows what it reveals. */
  shown: boolean
  handlers: OrbRevealHandlers
}

/** Whether the face reveals, while *enabled*. *anyFocus*: a focus inside it
 *  reveals it however it came, not only a Tab's. */
export function useOrbReveal(enabled: boolean, anyFocus = false): OrbReveal {
  const [hovered, setHovered] = useState(false)
  const [focused, setFocused] = useState(false)
  if (!enabled && (hovered || focused)) {
    setHovered(false)
    setFocused(false)
  }

  const on = useRef(enabled)
  /** The pointer reveals the face, as the handlers know it. */
  const over = useRef(false)
  const entering = useRef<Timer | null>(null)
  const leaving = useRef<Timer | null>(null)
  /** The Tab key went down in the running task. */
  const tabbed = useRef(false)

  const settle = useCallback((timer: { current: Timer | null }) => {
    if (timer.current === null) return
    clearTimeout(timer.current)
    timer.current = null
  }, [])

  useLayoutEffect(() => {
    on.current = enabled
    if (enabled) return
    settle(entering)
    settle(leaving)
    over.current = false
  }, [enabled, settle])

  useEffect(() => () => {
    settle(entering)
    settle(leaving)
  }, [settle])

  // The focus the Tab key moves arrives in the task its key went down in, so
  // the Tab counts only until that task is over. A Tab past the last stop, or
  // a Shift+Tab before the first, leaves nothing focused: it took the focus
  // out of the page, and the shell brings it back to the other end in a later
  // task. That Tab counts until its key comes up.
  useEffect(() => {
    let clear: Timer | null = null
    const onKey = (e: KeyboardEvent) => {
      if (clear !== null) clearTimeout(clear)
      clear = null
      tabbed.current = e.key === 'Tab'
      if (tabbed.current) clear = setTimeout(() => { if (document.activeElement !== document.body) tabbed.current = false }, 0)
    }
    const onKeyUp = (e: KeyboardEvent) => { if (e.key === 'Tab') tabbed.current = false }
    const onPress = () => { tabbed.current = false }
    window.addEventListener('keydown', onKey, true)
    window.addEventListener('keyup', onKeyUp, true)
    window.addEventListener('pointerdown', onPress, true)
    return () => {
      if (clear !== null) clearTimeout(clear)
      window.removeEventListener('keydown', onKey, true)
      window.removeEventListener('keyup', onKeyUp, true)
      window.removeEventListener('pointerdown', onPress, true)
    }
  }, [])

  // The pointer is on the face: reveal once it stayed REVEAL_IN_MS. A move
  // counts as well as an entry, for a face that became able to reveal under
  // a pointer already on it.
  const onPointer = useCallback((e: PointerEvent<HTMLElement>) => {
    if (!on.current || e.pointerType === 'touch') return
    settle(leaving)
    if (over.current || entering.current !== null) return
    entering.current = setTimeout(() => {
      entering.current = null
      if (!on.current) return
      over.current = true
      setHovered(true)
    }, REVEAL_IN_MS)
  }, [settle])
  const onPointerLeave = useCallback(() => {
    settle(entering)
    if (!over.current || leaving.current !== null) return
    leaving.current = setTimeout(() => {
      leaving.current = null
      over.current = false
      setHovered(false)
    }, REVEAL_OUT_MS)
  }, [settle])
  const onFocus = useCallback((e: FocusEvent<HTMLElement>) => {
    if (on.current && (anyFocus || (tabbed.current && focusVisible(e.target)))) setFocused(true)
  }, [anyFocus])
  const onBlur = useCallback((e: FocusEvent<HTMLElement>) => {
    const next = e.relatedTarget
    if (!(next instanceof Node) || !e.currentTarget.contains(next)) setFocused(false)
  }, [])

  const handlers = useMemo(
    () => ({ onPointerEnter: onPointer, onPointerMove: onPointer, onPointerLeave, onFocus, onBlur }),
    [onPointer, onPointerLeave, onFocus, onBlur],
  )
  return { shown: enabled && (hovered || focused), handlers }
}
