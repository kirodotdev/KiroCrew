import { createContext, useEffect, type RefObject } from 'react'
import { animate, useMotionValue, useReducedMotion } from 'framer-motion'
import { useIsTouchDevice } from './useIsTouchDevice'
import { deepActiveElement, isTypingElement } from '../utils/editableTarget'
import { pinchZoomed } from './useVisualViewport'

export const KeyboardChatViewportContext = createContext(false)
// Leave some space above the keyboard when there is room in portrait.
const KEYBOARD_CLEARANCE_PX = 20

function isLandscape(): boolean {
  // The keyboard can make a portrait viewport wider than it is tall.
  const type = window.screen.orientation?.type
  if (type) return type.startsWith('landscape')
  if (typeof window.orientation === 'number') return Math.abs(window.orientation) === 90
  return window.screen.width > window.screen.height
}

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
    let closing = false
    let frame = 0
    let width = 0
    let viewportWidth = vv.width
    let viewportBottom = vv.offsetTop + vv.height
    let viewportMoved = false
    let restingViewportHeight = vv.height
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
      const bottom = vv.offsetTop + vv.height
      viewportMoved ||= bottom !== viewportBottom
      viewportBottom = bottom
      if (pinchZoomed()) {
        // Pinch zoom also shrinks the view. Let the browser handle it.
        // Zoom Level's page scale (utils/viewportScale.ts) is not a pinch, and
        // neither is a scale the browser dropped below it on a rotation.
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
      if (Math.abs(viewportWidth - vv.width) >= 0.5) {
        // The viewport and page can finish rotating in different frames.
        restingViewportHeight = vv.height
        viewportWidth = vv.width
      }
      restingViewportHeight = Math.max(restingViewportHeight, vv.height)
      const css = getComputedStyle(outer)
      const naturalBottom = rect.bottom - (parseFloat(css.borderBottomWidth) || 0) - (parseFloat(css.paddingBottom) || 0)
      const focused = outer.contains(document.activeElement) && isTypingElement(deepActiveElement())
      const keyboardOpen = focused && restingViewportHeight - vv.height > 80
      // A shorter page after rotation must not keep the gap after blur.
      const clearance = !isLandscape() && keyboardOpen ? KEYBOARD_CLEARANCE_PX : 0
      if (!focused) restingViewportHeight = vv.height
      // After blur, the visible viewport can still have the old landscape height.
      const availableBottom = focused ? Math.min(naturalBottom, bottom) : naturalBottom
      const next = Math.max(0, availableBottom - inner.getBoundingClientRect().top - clearance)
      width = rect.width
      if (Math.abs(next - target) < 0.5 && !widthChanged) return
      // Smooth big keyboard jumps, and let a running animation use the latest height.
      const tween = !reduced && !widthChanged && (animation || closing || (viewportMoved && Math.abs(next - target) >= 80))
      const token = ++generation
      animation?.stop()
      animation = undefined
      target = next
      viewportMoved = false
      closing = false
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
      if (!isTypingElement(deepActiveElement())) return
      closing = false
      if (!locked) {
        // Start from the height on screen before handling keyboard resizes.
        locked = true
        // A rotation before the first focus changes the resting viewport height.
        if (Math.abs(viewportWidth - vv.width) >= 0.5) restingViewportHeight = vv.height
        width = outer.getBoundingClientRect().width
        viewportWidth = vv.width
        target = inner.getBoundingClientRect().height
        height.set(target)
        paint(target)
      }
      schedule()
    }
    const blur = () => {
      // Focus can leave before the browser starts its keyboard resize.
      closing = true
      schedule()
    }
    const observer = typeof ResizeObserver === 'undefined' ? undefined : new ResizeObserver(measure)
    observer?.observe(outer)
    outer.addEventListener('focusin', focus)
    outer.addEventListener('focusout', blur)
    vv.addEventListener('resize', schedule)
    vv.addEventListener('scroll', schedule)
    window.addEventListener('resize', schedule)
    window.addEventListener('orientationchange', schedule)
    window.screen.orientation?.addEventListener('change', schedule)
    if (outer.contains(document.activeElement)) focus()
    return () => {
      if (frame) cancelAnimationFrame(frame)
      generation += 1
      animation?.stop()
      observer?.disconnect()
      unbind()
      inner.style.height = ''
      outer.removeEventListener('focusin', focus)
      outer.removeEventListener('focusout', blur)
      vv.removeEventListener('resize', schedule)
      vv.removeEventListener('scroll', schedule)
      window.removeEventListener('resize', schedule)
      window.removeEventListener('orientationchange', schedule)
      window.screen.orientation?.removeEventListener('change', schedule)
    }
  }, [slot, pane, enabled, reduced, height])

  return enabled
}
