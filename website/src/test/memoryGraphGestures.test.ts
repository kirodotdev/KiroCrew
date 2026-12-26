import { afterEach, describe, expect, it, vi } from 'vitest'
import { attachGraphGestures, type GestureTarget } from '../pages/overview/memoryGraphGestures'
import { panBy, toLayout, toScreen, zoomAt, type View } from '../pages/overview/memoryGraph/graphView'
import { WHEEL_RELEASE_MS } from '../pages/overview/memoryGraph/zoomFloor'

const SIZE = { width: 400, height: 300 }

/** The real view maths behind the gestures, one layout unit per pixel at the start. */
function mount(overNode = false, selectBox = false) {
  const container = document.createElement('div')
  document.body.appendChild(container)
  const view: { current: View } = { current: { cx: 0, cy: 0, k: 1 } }
  const target: GestureTarget = {
    panBy: d => { view.current = panBy(view.current, d) },
    zoomAt: (at, f) => { view.current = zoomAt(view.current, SIZE, at, f) },
    release: vi.fn(),
  }
  const handlers = { overNode: () => overNode, onBox: vi.fn(), onSelect: vi.fn(), onClear: vi.fn(), selectBox: () => selectBox }
  const { detach, cancel } = attachGraphGestures(container, target, handlers)
  return { container, view, handlers, detach, cancel, release: target.release as ReturnType<typeof vi.fn> }
}
const pointer = (type: string, target: EventTarget, init: Record<string, unknown>, pointerType = 'mouse', pointerId = 1) => {
  const event = new MouseEvent(type, { bubbles: true, cancelable: true, ...init })
  Object.assign(event, { pointerId, pointerType })
  target.dispatchEvent(event)
  return event
}

// jsdom's WheelEvent drops the modifier keys from its init, so they are set on the event.
const wheel = (init: WheelEventInit, keys: { ctrlKey?: boolean; metaKey?: boolean } = {}) => {
  const event = new WheelEvent('wheel', { bubbles: true, cancelable: true, ...init })
  for (const [key, value] of Object.entries(keys)) Object.defineProperty(event, key, { value })
  return event
}

afterEach(() => { document.body.replaceChildren() })

describe('where a gesture lands on the drawing', () => {
  it('measures a box from inside the canvas border, where the canvas draws', () => {
    const { container, handlers } = mount(false, true)
    Object.defineProperty(container, 'clientLeft', { value: 1 })
    Object.defineProperty(container, 'clientTop', { value: 1 })
    pointer('pointerdown', container, { button: 0, clientX: 41, clientY: 31 })
    pointer('pointermove', window, { clientX: 141, clientY: 81 })
    pointer('pointerup', window, { clientX: 141, clientY: 81 })
    expect(handlers.onSelect).toHaveBeenCalledWith({ x: 40, y: 30, width: 100, height: 50 })
  })
})

describe('the memory graph gestures (Figma model)', () => {
  it('pans on a wheel without ctrl, leaving the zoom alone, and keeps the page still', () => {
    const { container, view } = mount()
    const event = wheel({ deltaX: 30, deltaY: 50 })
    container.dispatchEvent(event)
    expect(event.defaultPrevented).toBe(true)
    expect(view.current.k).toBe(1)
    expect(view.current.cx).toBeCloseTo(30)
    expect(view.current.cy).toBeCloseTo(-50)
  })

  it('zooms on a pinch (a wheel with ctrl) or Cmd + wheel, around the pointer', () => {
    const { container, view } = mount()
    container.dispatchEvent(wheel({ deltaY: -100 }, { ctrlKey: true }))
    expect(view.current.k).toBeGreaterThan(1)
    const zoomed = view.current.k
    container.dispatchEvent(wheel({ deltaY: 100 }, { metaKey: true }))
    expect(view.current.k).toBeLessThan(zoomed)
  })

  it('ends a wheel move once no wheel event came for WHEEL_RELEASE_MS, and never while they keep coming', () => {
    vi.useFakeTimers()
    try {
      const { container, release, detach } = mount()
      for (let i = 0; i < 20; i++) { container.dispatchEvent(wheel({ deltaY: 4 }, { ctrlKey: true })); vi.advanceTimersByTime(WHEEL_RELEASE_MS - 1) }
      expect(release).not.toHaveBeenCalled()
      vi.advanceTimersByTime(1)
      expect(release).toHaveBeenCalledTimes(1)
      // A wheel pan ends the same way: a pan during the fly back must not leave the view past the fit view.
      container.dispatchEvent(wheel({ deltaY: 40 }))
      vi.advanceTimersByTime(WHEEL_RELEASE_MS - 1)
      container.dispatchEvent(wheel({ deltaY: 4 }, { ctrlKey: true }))
      vi.advanceTimersByTime(WHEEL_RELEASE_MS - 1)
      expect(release).toHaveBeenCalledTimes(1)
      vi.advanceTimersByTime(1)
      expect(release).toHaveBeenCalledTimes(2)
      // Detached mid-zoom, it ends nothing later.
      container.dispatchEvent(wheel({ deltaY: 4 }, { ctrlKey: true }))
      detach()
      vi.advanceTimersByTime(WHEEL_RELEASE_MS * 2)
      expect(release).toHaveBeenCalledTimes(2)
    } finally { vi.useRealTimers() }
  })

  it('ends a mouse pan drag on its lift, after the hand lets go', () => {
    const { container, release } = mount()
    const order: string[] = []
    release.mockImplementation(() => order.push('release'))
    pointer('pointerdown', container, { button: 0, clientX: 100, clientY: 100 })
    pointer('pointermove', window, { clientX: 60, clientY: 100 })
    expect(release).not.toHaveBeenCalled()
    pointer('pointerup', window, { clientX: 60, clientY: 100 })
    expect(order).toEqual(['release'])
  })

  it('ends a pinch when the last finger lifts, not the first', () => {
    const { container, release } = mount()
    pointer('pointerdown', container, { clientX: 100, clientY: 100 }, 'touch', 1)
    pointer('pointerdown', container, { clientX: 200, clientY: 100 }, 'touch', 2)
    pointer('pointermove', window, { clientX: 150, clientY: 100 }, 'touch', 2)
    pointer('pointerup', window, { clientX: 150, clientY: 100 }, 'touch', 2)
    expect(release).not.toHaveBeenCalled()
    pointer('pointermove', window, { clientX: 90, clientY: 100 }, 'touch', 1)
    pointer('pointercancel', window, { clientX: 90, clientY: 100 }, 'touch', 1)
    expect(release).toHaveBeenCalledTimes(1)
  })

  it('with the select switch on, draws a box on a drag and hands it over without moving the view, over a memory too', () => {
    const { container, view, handlers } = mount(true, true)
    pointer('pointerdown', container, { button: 0, clientX: 10, clientY: 10 })
    pointer('pointermove', window, { clientX: 120, clientY: 90 })
    expect(handlers.onBox).toHaveBeenLastCalledWith({ x: 10, y: 10, width: 110, height: 80 })
    pointer('pointerup', window, { clientX: 120, clientY: 90 })
    expect(handlers.onSelect).toHaveBeenCalledWith({ x: 10, y: 10, width: 110, height: 80 })
    expect(view.current).toEqual({ cx: 0, cy: 0, k: 1 })
  })

  it('cancels a box drag without selecting on pointer-up and allows a new drag', () => {
    const { container, handlers, cancel, detach } = mount(false, true)
    try {
      pointer('pointerdown', container, { button: 0, clientX: 10, clientY: 10 })
      pointer('pointermove', window, { clientX: 120, clientY: 90 })
      cancel()
      expect(handlers.onBox).toHaveBeenLastCalledWith(null)
      pointer('pointerup', window, { clientX: 120, clientY: 90 })
      expect(handlers.onSelect).not.toHaveBeenCalled()
      pointer('pointerdown', container, { button: 0, clientX: 10, clientY: 10 })
      pointer('pointermove', window, { clientX: 120, clientY: 90 })
      pointer('pointerup', window, { clientX: 120, clientY: 90 })
      expect(handlers.onSelect).toHaveBeenCalledTimes(1)
    } finally { detach() }
  })

  it('keeps a pan and a pinch going when a box is cancelled', () => {
    const { container, view, cancel, detach } = mount()
    try {
      pointer('pointerdown', container, { button: 0, clientX: 100, clientY: 100 })
      pointer('pointermove', window, { clientX: 80, clientY: 100 })
      const panned = view.current.cx
      cancel()
      pointer('pointermove', window, { clientX: 60, clientY: 100 })
      expect(view.current.cx).not.toBe(panned)
      pointer('pointerup', window, { clientX: 60, clientY: 100 })
      const touch = (type: string, target: EventTarget, id: number, x: number) => {
        const event = new MouseEvent(type, { bubbles: true, cancelable: true, clientX: x, clientY: 100 })
        Object.assign(event, { pointerId: id, pointerType: 'touch' })
        target.dispatchEvent(event)
      }
      touch('pointerdown', container, 11, 100); touch('pointerdown', container, 12, 200)
      touch('pointermove', window, 12, 240)
      const pinched = view.current.k
      cancel()
      touch('pointermove', window, 12, 300)
      expect(view.current.k).not.toBe(pinched)
    } finally { detach() }
  })

  it('with the switch off, pans on a plain mouse drag, with the grabbing cursor while it moves, and draws no box', () => {
    const { container, view, handlers } = mount()
    pointer('pointerdown', container, { button: 0, clientX: 100, clientY: 100 })
    expect(container.style.cursor).toBe('')
    pointer('pointermove', window, { clientX: 60, clientY: 100 })
    expect(container.style.cursor).toBe('grabbing')
    pointer('pointerup', window, { clientX: 60, clientY: 100 })
    expect(container.style.cursor).toBe('')
    // The content follows the hand: dragging left moves the view right.
    expect(view.current.cx).toBeCloseTo(40)
    expect(handlers.onBox).not.toHaveBeenCalled()
    expect(handlers.onSelect).not.toHaveBeenCalled()
    expect(handlers.onClear).not.toHaveBeenCalled()
  })

  it('with the switch off, leaves a press on a memory to its click: no pan, no box', () => {
    const { container, view, handlers } = mount(true)
    pointer('pointerdown', container, { button: 0, clientX: 10, clientY: 10 })
    pointer('pointermove', window, { clientX: 90, clientY: 90 })
    pointer('pointerup', window, { clientX: 90, clientY: 90 })
    expect(view.current).toEqual({ cx: 0, cy: 0, k: 1 })
    expect(handlers.onBox).not.toHaveBeenCalled()
  })

  it('clears the selection on a plain click on empty canvas, switch on or off', () => {
    for (const on of [false, true]) {
      const { container, handlers, detach } = mount(false, on)
      pointer('pointerdown', container, { button: 0, clientX: 50, clientY: 50 })
      pointer('pointerup', window, { clientX: 50, clientY: 50 })
      expect(handlers.onClear).toHaveBeenCalledTimes(1)
      expect(handlers.onSelect).not.toHaveBeenCalled()
      detach()
    }
  })

  it('gives Space no meaning: it is not taken from the page, and a drag after it still pans', () => {
    const { container, view, handlers } = mount()
    const event = new KeyboardEvent('keydown', { code: 'Space', key: ' ', bubbles: true, cancelable: true })
    window.dispatchEvent(event)
    expect(event.defaultPrevented).toBe(false)
    expect(container.style.cursor).toBe('')
    pointer('pointerdown', container, { button: 0, clientX: 100, clientY: 100 })
    pointer('pointermove', window, { clientX: 60, clientY: 100 })
    pointer('pointerup', window, { clientX: 60, clientY: 100 })
    window.dispatchEvent(new KeyboardEvent('keyup', { code: 'Space', key: ' ' }))
    expect(view.current.cx).toBeCloseTo(40)
    expect(handlers.onBox).not.toHaveBeenCalled()
  })

  it('pans on a middle-button drag too', () => {
    const { container, view } = mount()
    pointer('pointerdown', container, { button: 1, clientX: 100, clientY: 100 })
    pointer('pointermove', window, { clientX: 100, clientY: 50 })
    pointer('pointerup', window, { clientX: 100, clientY: 50 })
    expect(view.current.cy).toBeCloseTo(-50)
  })

  it('pans with one finger and zooms with two on a touch screen, with no box', () => {
    const { container, view, handlers } = mount()
    pointer('pointerdown', container, { clientX: 100, clientY: 100 }, 'touch', 1)
    pointer('pointermove', window, { clientX: 70, clientY: 100 }, 'touch', 1)
    expect(view.current.cx).toBeCloseTo(30)
    pointer('pointerdown', container, { clientX: 170, clientY: 100 }, 'touch', 2)
    const before = view.current.k
    // The fingers spread from 100 px apart to 200 px: twice the zoom.
    pointer('pointermove', window, { clientX: 270, clientY: 100 }, 'touch', 2)
    expect(view.current.k).toBeCloseTo(before * 2)
    pointer('pointerup', window, { clientX: 270, clientY: 100 }, 'touch', 2)
    pointer('pointerup', window, { clientX: 70, clientY: 100 }, 'touch', 1)
    expect(handlers.onBox).not.toHaveBeenCalled()
  })

  it('keeps the starting midpoint layout point under the moving pinch midpoint', () => {
    const { container, view, detach } = mount()
    try {
      const fixed = toLayout(view.current, SIZE, { x: 150, y: 100 })
      pointer('pointerdown', container, { clientX: 100, clientY: 100 }, 'touch', 1)
      pointer('pointerdown', container, { clientX: 200, clientY: 100 }, 'touch', 2)
      pointer('pointermove', window, { clientX: 300, clientY: 100 }, 'touch', 2)

      expect(view.current.k).toBeCloseTo(2)
      const landed = toScreen(view.current, SIZE, fixed)
      expect(landed.x).toBeCloseTo(200)
      expect(landed.y).toBeCloseTo(100)
    } finally { detach() }
  })

  it('keeps the browser from taking touch pans and pinches, and gives them back on detach', () => {
    const container = document.createElement('div')
    container.style.touchAction = 'pan-y'
    const target: GestureTarget = { panBy: vi.fn(), zoomAt: vi.fn() }
    const { detach } = attachGraphGestures(container, target, { overNode: () => false, onBox: vi.fn(), onSelect: vi.fn(), onClear: vi.fn() })
    expect(container.style.touchAction).toBe('none')
    detach()
    expect(container.style.touchAction).toBe('pan-y')
  })
})

describe('one finger while the touch select switch is on', () => {
  it('draws a box where it would pan and hands it over, over a memory too', () => {
    const { container, view, handlers, detach } = mount(true, true)
    try {
      pointer('pointerdown', container, { clientX: 40, clientY: 30 }, 'touch', 7)
      pointer('pointermove', window, { clientX: 140, clientY: 80 }, 'touch', 7)
      expect(handlers.onBox).toHaveBeenLastCalledWith({ x: 40, y: 30, width: 100, height: 50 })
      pointer('pointerup', window, { clientX: 140, clientY: 80 }, 'touch', 7)
      expect(handlers.onBox).toHaveBeenLastCalledWith(null)
      expect(handlers.onSelect).toHaveBeenCalledWith({ x: 40, y: 30, width: 100, height: 50 })
      expect(view.current).toEqual({ cx: 0, cy: 0, k: 1 })
    } finally { detach() }
  })

  it('selects nothing and clears nothing on a tap, which stays a click', () => {
    const { container, handlers, detach } = mount(false, true)
    try {
      const down = pointer('pointerdown', container, { clientX: 40, clientY: 30 }, 'touch', 7)
      pointer('pointermove', window, { clientX: 42, clientY: 31 }, 'touch', 7)
      pointer('pointerup', window, { clientX: 42, clientY: 31 }, 'touch', 7)
      expect(down.defaultPrevented).toBe(false)
      expect(handlers.onSelect).not.toHaveBeenCalled()
      expect(handlers.onClear).not.toHaveBeenCalled()
      expect(handlers.onBox).toHaveBeenLastCalledWith(null)
    } finally { detach() }
  })

  it('drops the box when a second finger lands, and the two fingers zoom', () => {
    const { container, view, handlers, detach } = mount(false, true)
    try {
      pointer('pointerdown', container, { clientX: 100, clientY: 100 }, 'touch', 1)
      pointer('pointermove', window, { clientX: 70, clientY: 100 }, 'touch', 1)
      expect(view.current.cx).toBe(0)
      pointer('pointerdown', container, { clientX: 170, clientY: 100 }, 'touch', 2)
      expect(handlers.onBox).toHaveBeenLastCalledWith(null)
      // The fingers spread from 100 px apart to 200 px: twice the zoom.
      pointer('pointermove', window, { clientX: 270, clientY: 100 }, 'touch', 2)
      expect(view.current.k).toBeCloseTo(2)
      pointer('pointerup', window, { clientX: 270, clientY: 100 }, 'touch', 2)
      pointer('pointerup', window, { clientX: 70, clientY: 100 }, 'touch', 1)
      expect(handlers.onSelect).not.toHaveBeenCalled()
    } finally { detach() }
  })

  it('drops the box of a finger the browser took away', () => {
    const { container, handlers, detach } = mount(false, true)
    try {
      pointer('pointerdown', container, { clientX: 40, clientY: 30 }, 'touch', 7)
      pointer('pointermove', window, { clientX: 140, clientY: 80 }, 'touch', 7)
      pointer('pointercancel', window, { clientX: 140, clientY: 80 }, 'touch', 7)
      expect(handlers.onBox).toHaveBeenLastCalledWith(null)
      expect(handlers.onSelect).not.toHaveBeenCalled()
      // The next finger draws again.
      pointer('pointerdown', container, { clientX: 10, clientY: 10 }, 'touch', 8)
      pointer('pointermove', window, { clientX: 60, clientY: 60 }, 'touch', 8)
      pointer('pointerup', window, { clientX: 60, clientY: 60 }, 'touch', 8)
      expect(handlers.onSelect).toHaveBeenCalledTimes(1)
    } finally { detach() }
  })
})
