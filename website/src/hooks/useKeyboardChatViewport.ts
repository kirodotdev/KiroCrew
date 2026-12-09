import { createContext, useEffect, type RefObject } from 'react'
import { animate, useMotionValue, useReducedMotion } from 'framer-motion'
import { useIsTouchDevice } from './useIsTouchDevice'

export const KeyboardChatViewportContext = createContext(false)
// Leave some space between the composer and the keyboard.
const KEYBOARD_CLEARANCE_PX = 20

/**
 * Resize the message list and composer together when the keyboard opens or closes.
 *
 * The browser can resize the outer box in one step. Change the inner height
 * separately so the messages and input move together instead of jumping.
 */
export function useKeyboardChatViewport(slot: RefObject<HTMLElement | null>, pane: RefObject<HTMLElement | null>): boolean {
  const touch = useIsTouchDevice()
  const reduced = useReducedMotion()
  const height = useMotionValue(0)
  const enabled = touch && typeof window !== 'undefined' && !!window.visualViewport

  useEffect(() => {
    const outer = slot.current
    const inner = pane.current
    const vv = window.visualViewport
    if (!enabled || !outer || !inner || !vv) return
    let locked = false
    let frame = 0
    let width = 0
    let viewportWidth = vv.width
    let viewportBottom = vv.offsetTop + vv.height
    let viewportMoved = false
    let restingViewportHeight = vv.height
    let restingSlotHeight = 0
    let clearance = 0
    let target = 0
    let generation = 0
    let animation: ReturnType<typeof animate> | undefined
    // Use whole pixels to match the message list's clientHeight.
    const paint = (value: number) => { inner.style.height = `${Math.round(value)}px` }
    const unbind = height.on('change', paint)
    const measure = () => {
      if (!locked) return
      const rect = outer.getBoundingClientRect()
      const widthChanged = Math.abs(width - rect.width) >= 0.5
      if (widthChanged && Math.abs(viewportWidth - vv.width) >= 0.5) {
        // A side panel can narrow the chat without changing the viewport.
        restingViewportHeight = vv.height
        restingSlotHeight = rect.height
        viewportWidth = vv.width
      }
      restingViewportHeight = Math.max(restingViewportHeight, vv.height)
      const bottom = vv.offsetTop + vv.height
      viewportMoved ||= bottom !== viewportBottom
      viewportBottom = bottom
      if (Math.abs((vv.scale ?? 1) - 1) > 0.01) {
        // Pinch zoom also shrinks the view. Let the browser handle it.
        generation += 1
        animation?.stop()
        animation = undefined
        inner.style.height = ''
        target = inner.getBoundingClientRect().height
        height.set(target)
        inner.style.height = ''
        viewportMoved = false
        return
      }
      const css = getComputedStyle(outer)
      const naturalBottom = rect.bottom - (parseFloat(css.borderBottomWidth) || 0) - (parseFloat(css.paddingBottom) || 0)
      // The viewport may grow before the page does. Keep the gap while the page
      // is still much shorter, so the composer does not drop by 20px on its own.
      const keyboardOpen = restingViewportHeight - vv.height > 80
      const layoutStillReduced = clearance > 0 && restingSlotHeight - rect.height > 80
      clearance = keyboardOpen || layoutStillReduced ? KEYBOARD_CLEARANCE_PX : 0
      const next = Math.max(0, Math.min(naturalBottom, bottom) - inner.getBoundingClientRect().top - clearance)
      width = rect.width
      if (Math.abs(next - target) < 0.5 && !widthChanged) return
      // Smooth big keyboard jumps, and let a running animation use the latest height.
      const tween = !reduced && !widthChanged && (animation || (viewportMoved && Math.abs(next - target) >= 80))
      const token = ++generation
      animation?.stop()
      animation = undefined
      target = next
      viewportMoved = false
      if (tween) {
        animation = animate(height, next, {
          type: 'tween', duration: 0.2, ease: [0.2, 0, 0, 1],
          // Ignore the finish callback from an animation that has been replaced.
          onComplete: () => { if (token === generation) animation = undefined },
        })
      } else {
        height.set(next)
      }
    }
    const schedule = () => {
      if (!frame) frame = requestAnimationFrame(() => { frame = 0; measure() })
    }
    const focus = () => {
      if (!locked) {
        // Start from the height on screen before handling keyboard resizes.
        locked = true
        // A rotation before the first focus changes the resting viewport height.
        if (Math.abs(viewportWidth - vv.width) >= 0.5) restingViewportHeight = vv.height
        width = outer.getBoundingClientRect().width
        viewportWidth = vv.width
        restingSlotHeight = outer.getBoundingClientRect().height
        target = inner.getBoundingClientRect().height
        height.set(target)
        paint(target)
      }
      schedule()
    }
    const observer = typeof ResizeObserver === 'undefined' ? undefined : new ResizeObserver(measure)
    observer?.observe(outer)
    outer.addEventListener('focusin', focus)
    vv.addEventListener('resize', schedule)
    vv.addEventListener('scroll', schedule)
    window.addEventListener('resize', schedule)
    if (outer.contains(document.activeElement)) focus()
    return () => {
      if (frame) cancelAnimationFrame(frame)
      generation += 1
      animation?.stop()
      observer?.disconnect()
      unbind()
      inner.style.height = ''
      outer.removeEventListener('focusin', focus)
      vv.removeEventListener('resize', schedule)
      vv.removeEventListener('scroll', schedule)
      window.removeEventListener('resize', schedule)
    }
  }, [slot, pane, enabled, reduced, height])

  return enabled
}
