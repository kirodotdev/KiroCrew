/**
 * Gestures on the memory graph, on the Figma model:
 *
 * - a two-finger swipe or a mouse wheel pans;
 * - a trackpad pinch (a wheel with ctrlKey) or Ctrl/Cmd + wheel zooms around the pointer;
 * - press and drag on the canvas pans, as does a middle-button drag (a press on a
 *   memory stays its click); a plain click on empty canvas clears the selection;
 * - on a touch screen, one finger pans and two fingers pinch to zoom (and pan
 *   with their midpoint); a tap still clicks;
 * - a hand's move ends when the last finger lifts, a pan drag lifts, or no wheel
 *   event (a zoom or a pan) came for WHEEL_RELEASE_MS (a wheel has no lift): `release` says so;
 * - while `selectBox` says so (the select switch, on a mouse and a touch screen
 *   alike), a press and drag, or one finger, draws the selection box instead, over
 *   a memory too; on a touch screen a second finger drops it and pinches.
 *
 * The canvas's own pan and zoom are off, so nothing else reacts. Every wheel is a
 * non-passive listener that calls preventDefault, so the page never scrolls under
 * the graph.
 */
import { WHEEL_RELEASE_MS } from './memoryGraph/zoomFloor'

export type Point = { x: number; y: number }
/** What the gestures move: the view, by screen pixels. */
export type GestureTarget = {
  /** Slide the content by `delta` screen pixels the other way (a scroll). */
  panBy(delta: Point): void
  /** Zoom by `factor` (above 1 zooms out), keeping the point under `at` in place. */
  zoomAt(at: Point, factor: number): void
  /** A hand holds the view (a pan drag or a finger is down) or lets it go. */
  hold?(down: boolean): void
  /** A hand's move ended: the last finger or a pan drag lifted, or the wheel went quiet. */
  release?(): void
}
export type Box = { x: number; y: number; width: number; height: number }

const ZOOM_SPEED = 0.01
/** Largest wheel delta one event zooms by: e^(40 * 0.01), about 1.5x. */
const MAX_WHEEL_STEP = 40
/** A press that moves less than this is a click, not a box. */
const DRAG_SLOP = 4

const rectOf = (a: Point, b: Point): Box => ({ x: Math.min(a.x, b.x), y: Math.min(a.y, b.y), width: Math.abs(a.x - b.x), height: Math.abs(a.y - b.y) })

function pixels(event: WheelEvent, height: number): Point {
  const scale = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? height : 1
  return { x: event.deltaX * scale, y: event.deltaY * scale }
}

export type GestureHandlers = {
  /** Whether a node is under the pointer (a press there is a node click, not a box). */
  overNode: () => boolean
  onBox: (box: Box | null) => void
  /** A box drag begins: the picture it is drawn on is the one its box means. */
  onBoxStart?: () => void
  onSelect: (box: Box) => void
  onClear: () => void
  /** Whether a drag (a mouse or one finger) draws a box now, where it would pan. */
  selectBox?: () => boolean
}

/** Wire the gestures to `container`; returns cleanup and gesture cancellation. */
export function attachGraphGestures(container: HTMLElement, target: GestureTarget, handlers: GestureHandlers): { detach: () => void; cancel: () => void } {
  let drag: { mode: 'pan' | 'box'; start: Point; last: Point; moved: boolean; pointerId: number } | null = null
  const touches = new Map<number, Point>()
  let quiet: ReturnType<typeof setTimeout> | null = null
  // Inside the container's border: the content box is where the canvas draws.
  const local = (event: MouseEvent): Point => { const r = container.getBoundingClientRect(); return { x: event.clientX - r.left - container.clientLeft, y: event.clientY - r.top - container.clientTop } }
  const cursor = () => { container.style.cursor = drag?.mode === 'pan' && drag.moved ? 'grabbing' : '' }

  const wheel = (event: WheelEvent) => {
    event.preventDefault()
    const delta = pixels(event, container.clientHeight)
    // A mouse wheel notch (100+) zooms 1.5x at most; a pinch's small steps are unchanged.
    if (event.ctrlKey || event.metaKey) target.zoomAt(local(event), Math.exp(Math.max(-MAX_WHEEL_STEP, Math.min(MAX_WHEEL_STEP, delta.y)) * ZOOM_SPEED))
    else target.panBy(delta)
    if (quiet) clearTimeout(quiet)
    quiet = setTimeout(() => { quiet = null; target.release?.() }, WHEEL_RELEASE_MS)
  }
  const down = (event: PointerEvent) => {
    if (event.pointerType === 'touch') {
      const at = local(event)
      if (!touches.size && !drag && handlers.selectBox?.()) {
        drag = { mode: 'box', start: at, last: at, moved: false, pointerId: event.pointerId }
        handlers.onBox(rectOf(at, at)); handlers.onBoxStart?.()
      } else if (drag?.mode === 'box' && touches.has(drag.pointerId)) {
        // A second finger drops the box: two fingers zoom and move the map.
        cancel()
        target.hold?.(true)
      } else if (!touches.size) target.hold?.(true)
      touches.set(event.pointerId, at)
      return
    }
    if (event.button !== 0 && event.button !== 1) return
    const box = event.button === 0 && !!handlers.selectBox?.()
    // With the switch off, a press on a memory is its click, not a pan.
    if (event.button === 0 && !box && handlers.overNode()) return
    const pan = !box
    event.preventDefault()
    const at = local(event)
    drag = { mode: pan ? 'pan' : 'box', start: at, last: at, moved: false, pointerId: event.pointerId }
    container.setPointerCapture?.(event.pointerId)
    if (pan) target.hold?.(true)
    else { handlers.onBox(rectOf(at, at)); handlers.onBoxStart?.() }
    cursor()
  }
  const touchMove = (event: PointerEvent) => {
    const before = touches.get(event.pointerId)
    if (!before) return
    const at = local(event)
    if (drag?.mode === 'box' && drag.pointerId === event.pointerId) {
      if (drag.moved || Math.hypot(at.x - drag.start.x, at.y - drag.start.y) >= DRAG_SLOP) { drag.moved = true; handlers.onBox(rectOf(drag.start, at)) }
    } else if (touches.size === 1) {
      target.panBy({ x: before.x - at.x, y: before.y - at.y })
    } else if (touches.size === 2) {
      const [other] = [...touches.entries()].filter(([id]) => id !== event.pointerId).map(([, p]) => p)
      const was = Math.hypot(before.x - other.x, before.y - other.y)
      const now = Math.hypot(at.x - other.x, at.y - other.y)
      const midBefore = { x: (before.x + other.x) / 2, y: (before.y + other.y) / 2 }
      const midNow = { x: (at.x + other.x) / 2, y: (at.y + other.y) / 2 }
      if (was > 0 && now > 0) target.zoomAt(midBefore, was / now)
      target.panBy({ x: midBefore.x - midNow.x, y: midBefore.y - midNow.y })
    }
    touches.set(event.pointerId, at)
  }
  const move = (event: PointerEvent) => {
    if (event.pointerType === 'touch') { touchMove(event); return }
    if (!drag) return
    const at = local(event)
    if (!drag.moved && Math.hypot(at.x - drag.start.x, at.y - drag.start.y) < DRAG_SLOP) return
    if (!drag.moved) { drag.moved = true; cursor() }
    if (drag.mode === 'pan') target.panBy({ x: drag.last.x - at.x, y: drag.last.y - at.y })
    else handlers.onBox(rectOf(drag.start, at))
    drag.last = at
  }
  const up = (event: PointerEvent) => {
    if (event.pointerType === 'touch') {
      if (!touches.delete(event.pointerId)) return
      if (drag?.mode !== 'box' || drag.pointerId !== event.pointerId) { if (!touches.size) { target.hold?.(false); target.release?.() } return }
      // A finger that only tapped selects nothing, and one the browser took away drops its box.
      const done = drag
      drag = null
      handlers.onBox(null)
      if (done.moved && event.type === 'pointerup') handlers.onSelect(rectOf(done.start, local(event)))
      return
    }
    if (!drag) return
    const done = drag
    drag = null
    container.releasePointerCapture?.(event.pointerId)
    cursor()
    if (done.mode !== 'box') {
      target.hold?.(false); target.release?.()
      // A plain click on empty canvas clears the selection.
      if (!done.moved && event.button === 0 && event.type === 'pointerup') handlers.onClear()
      return
    }
    handlers.onBox(null)
    // A plain click on empty canvas clears the selection.
    if (done.moved) handlers.onSelect(rectOf(done.start, local(event)))
    else handlers.onClear()
  }
  // Drops a box being drawn. A pan or pinch is the user's own move, not a
  // selection, so it keeps going whatever clears the selection.
  const cancel = () => {
    const done = drag
    if (done?.mode !== 'box') return
    drag = null
    container.releasePointerCapture?.(done.pointerId)
    cursor()
    handlers.onBox(null)
  }
  const middle = (event: MouseEvent) => { if (event.button === 1) event.preventDefault() }

  // Without this the browser takes a touch pan or pinch and fires pointercancel.
  const touchAction = container.style.touchAction
  container.style.touchAction = 'none'
  container.addEventListener('wheel', wheel, { passive: false })
  container.addEventListener('pointerdown', down, { capture: true })
  container.addEventListener('mousedown', middle)
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', up)
  window.addEventListener('pointercancel', up)
  const detach = () => {
    if (quiet) clearTimeout(quiet)
    container.removeEventListener('wheel', wheel)
    container.removeEventListener('pointerdown', down, { capture: true })
    container.removeEventListener('mousedown', middle)
    window.removeEventListener('pointermove', move)
    window.removeEventListener('pointerup', up)
    window.removeEventListener('pointercancel', up)
    container.style.touchAction = touchAction
  }
  return { detach, cancel }
}
