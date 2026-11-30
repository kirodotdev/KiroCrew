import { useEffect, useLayoutEffect, useRef, type MutableRefObject, type RefObject } from 'react'
import { animate, useMotionValue, useReducedMotion } from 'framer-motion'
import { useIsTouchDevice } from './useIsTouchDevice'

// Smooth big keyboard jumps while keeping the browser's small animation steps.
const JUMP_PX = 80

/**
 * Smooth keyboard jumps for a composer outside the shared chat viewport.
 *
 * Keep this movement separate from the padding set by useKeyboardLift.
 * That hook subtracts the movement when checking how much the keyboard covers.
 */
export function useKeyboardDockMotion(ref: RefObject<HTMLElement | null>, lift: number, offset: MutableRefObject<number>, enabled = true) {
  const touch = useIsTouchDevice()
  const reduced = useReducedMotion()
  const y = useMotionValue(0)
  const reconcile = useRef(() => {})

  useLayoutEffect(() => { reconcile.current() }, [lift])

  useEffect(() => {
    const el = ref.current
    const vv = window.visualViewport
    if (!enabled || !el || !vv || !touch || reduced) return
    let frame = 0
    let previous: { bottom: number; viewport: number; width: number } | undefined
    let hadFocus = el.contains(document.activeElement)
    let viewportMoved = false
    let animation: ReturnType<typeof animate> | undefined
    let generation = 0
    const paint = (value: number) => {
      offset.current = value
      el.style.translate = value ? `0px ${value}px` : ''
    }
    const unbind = y.on('change', paint)
    const update = () => {
      const bottom = el.getBoundingClientRect().bottom - offset.current - parseFloat(getComputedStyle(el).paddingBottom || '0')
      const viewport = vv.offsetTop + vv.height
      const width = document.documentElement.clientWidth
      const next = { bottom, viewport, width }
      if (previous) {
        viewportMoved ||= previous.viewport !== viewport
        // Tiny rounding errors should not count as a real move.
        const delta = previous.bottom - bottom
        if (width !== previous.width || Math.abs((vv.scale ?? 1) - 1) > 0.01) {
          generation += 1
          animation?.stop()
          animation = undefined
          y.set(0)
          viewportMoved = false
        } else if (Math.abs(delta) >= 0.5) {
          if (animation || (hadFocus && viewportMoved && Math.abs(delta) >= JUMP_PX)) {
            const token = ++generation
            animation?.stop()
            y.set(y.get() + delta)
            animation = animate(y, 0, {
              type: 'tween', duration: 0.2, ease: [0.2, 0, 0, 1],
              onComplete: () => {
                if (token !== generation) return
                animation = undefined
              },
            })
          }
          viewportMoved = false
        }
      }
      previous = next
    }
    const schedule = () => {
      if (!frame) frame = requestAnimationFrame(() => { frame = 0; update() })
    }
    const focusIn = () => { if (el.contains(document.activeElement)) hadFocus = true }
    const focusOut = () => { if (hadFocus) viewportMoved = true }
    const observer = typeof ResizeObserver === 'undefined' ? undefined : new ResizeObserver(update)
    // Read the starting size next frame so mounting does not force a page layout.
    frame = requestAnimationFrame(() => {
      frame = 0
      update()
      for (let ancestor: HTMLElement | null = el; ancestor; ancestor = ancestor.parentElement) observer?.observe(ancestor)
    })
    reconcile.current = update
    vv.addEventListener('resize', schedule)
    vv.addEventListener('scroll', schedule)
    window.addEventListener('resize', schedule)
    el.addEventListener('focusin', focusIn)
    el.addEventListener('focusout', focusOut)
    return () => {
      reconcile.current = () => {}
      if (frame) cancelAnimationFrame(frame)
      observer?.disconnect()
      generation += 1
      animation?.stop()
      unbind()
      y.set(0)
      paint(0)
      vv.removeEventListener('resize', schedule)
      vv.removeEventListener('scroll', schedule)
      window.removeEventListener('resize', schedule)
      el.removeEventListener('focusin', focusIn)
      el.removeEventListener('focusout', focusOut)
    }
  }, [ref, offset, touch, reduced, y, enabled])
}
