import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react'
import { flushSync } from 'react-dom'
import { pinchZoomed } from './useVisualViewport'

/**
 * Extra bottom padding a focused dock needs to clear the keyboard.
 *
 * Compare the box's bottom with the visible bottom (`offsetTop + height`).
 * This also accounts for the browser moving the page to show the focused field,
 * so we only add the space the keyboard still covers.
 *
 * Put the padding inside the box. Its content moves up, but its bottom edge
 * stays put, so measuring again does not keep adding more padding.
 *
 * The page can shrink after the visual viewport does. Watch the box's ancestors
 * too: they can move its bottom edge without changing the box's own size.
 *
 * Changing one dock's padding can also move a dock above it. Remeasure all docks
 * when a lift changes, even if there is no new viewport or focus event.
 */
const remeasureAll = new Set<() => void>()

export function useKeyboardLift(ref: RefObject<HTMLElement | null>, enabled: boolean): number {
  const [lift, setLift] = useState(0)
  const latestLift = useRef({ rendered: 0, requested: 0 })

  useLayoutEffect(() => { latestLift.current.rendered = lift }, [lift])

  useEffect(() => { remeasureAll.forEach(update => update()) }, [lift])

  useEffect(() => {
    if (!enabled || typeof window === 'undefined') {
      latestLift.current.requested = 0
      setLift(0)
      return
    }
    const vv = window.visualViewport
    if (!vv) return
    // Viewport and window events can arrive together. Read them once per frame.
    let frame = 0
    let observer: ResizeObserver | undefined
    let observed: HTMLElement | null = null
    const measure = (beforePaint: boolean) => {
      const el = ref.current
      const focused = !!el && el.contains(document.activeElement)
      const watch = focused ? el : null
      if (observer && observed !== watch) {
        observer.disconnect()
        observed = watch
        for (let ancestor = watch; ancestor; ancestor = ancestor.parentElement) observer.observe(ancestor)
      }
      // Leave pinch zoom to the browser instead of adding keyboard padding.
      // Zoom Level's page scale (utils/viewportScale.ts) is not a pinch, and
      // neither is a scale the browser dropped below it on a rotation.
      const zoomed = pinchZoomed()
      const bottom = el ? el.getBoundingClientRect().bottom : 0
      const gap = zoomed ? 0 : bottom - vv.offsetTop - vv.height
      const nextLift = focused ? Math.max(0, Math.round(gap)) : 0
      const needsCommit = latestLift.current.rendered !== nextLift || latestLift.current.requested !== nextLift
      latestLift.current.requested = nextLift
      if (beforePaint) {
        // ResizeObserver runs before paint. Apply the new lift in the same frame.
        // Replace queued updates too, even if the rendered lift is already right.
        if (needsCommit) flushSync(() => setLift(nextLift))
      } else {
        setLift(nextLift)
      }
    }
    const update = () => {
      if (!frame) frame = requestAnimationFrame(() => { frame = 0; measure(false) })
    }
    if (typeof ResizeObserver !== 'undefined') observer = new ResizeObserver(() => {
      if (frame) cancelAnimationFrame(frame)
      frame = 0
      measure(true)
    })
    vv.addEventListener('resize', update)
    vv.addEventListener('scroll', update)
    window.addEventListener('resize', update)
    document.addEventListener('focusin', update)
    document.addEventListener('focusout', update)
    remeasureAll.add(update)
    // Read next frame to avoid laying out the whole page while it mounts.
    update()
    return () => {
      if (frame) cancelAnimationFrame(frame)
      observer?.disconnect()
      remeasureAll.delete(update)
      vv.removeEventListener('resize', update)
      vv.removeEventListener('scroll', update)
      window.removeEventListener('resize', update)
      document.removeEventListener('focusin', update)
      document.removeEventListener('focusout', update)
    }
  }, [ref, enabled])

  return lift
}
