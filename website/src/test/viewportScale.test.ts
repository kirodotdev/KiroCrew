import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import {
  applyViewportScale, clampViewportScale, stepViewportScale, viewportContentFor, userPinchScale,
  __resetViewportScaleForTests, VIEWPORT_SCALE_MAX, VIEWPORT_SCALE_MIN, installViewportScaleRotationReapply,
} from '../utils/viewportScale'
import { pinchZoomed } from '../hooks/useVisualViewport'

// The content index.html ships, with the keys the page scale must keep.
const SHIPPED = 'width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no, interactive-widget=resizes-content, viewport-fit=cover'

let meta: HTMLMetaElement
beforeEach(() => {
  __resetViewportScaleForTests()
  document.head.querySelectorAll('meta[name="viewport"]').forEach(m => m.remove())
  meta = document.createElement('meta')
  meta.name = 'viewport'
  meta.content = SHIPPED
  document.head.appendChild(meta)
})
afterEach(() => meta.remove())

describe('viewportContentFor', () => {
  it('returns the shipped content unchanged at 100%', () => {
    expect(viewportContentFor(SHIPPED, 100)).toBe(SHIPPED)
  })

  it('drops width=device-width and pins all three scales to the factor', () => {
    // With width=device-width kept, the layout viewport stays the device width
    // and the scaled shell runs off the screen; without it the browser lays the
    // page out on a viewport 1/factor as large, so full-height panels still fit.
    const out = viewportContentFor(SHIPPED, 150)
    const keys = out.split(',').map(s => s.trim())
    expect(keys).not.toContain('width=device-width')
    expect(keys).toEqual(expect.arrayContaining(['initial-scale=1.5', 'minimum-scale=1.5', 'maximum-scale=1.5']))
    expect(keys.filter(k => k.startsWith('maximum-scale'))).toHaveLength(1)
  })

  it('keeps the pinch off and the other shipped keys', () => {
    const keys = viewportContentFor(SHIPPED, 125).split(',').map(s => s.trim())
    expect(keys).toEqual(expect.arrayContaining(['user-scalable=no', 'interactive-widget=resizes-content', 'viewport-fit=cover']))
  })
})

describe('applyViewportScale', () => {
  it('rewrites the meta, and 100% restores the shipped content exactly', () => {
    applyViewportScale(200)
    expect(meta.content).toContain('initial-scale=2')
    applyViewportScale(100)
    expect(meta.content).toBe(SHIPPED)
  })

  it('never scales twice: each call starts from the shipped content', () => {
    applyViewportScale(150)
    applyViewportScale(150)
    applyViewportScale(125)
    expect(meta.content).toBe(viewportContentFor(SHIPPED, 125))
  })

  it('clamps to the ladder', () => {
    applyViewportScale(900)
    expect(meta.content).toContain(`initial-scale=${VIEWPORT_SCALE_MAX / 100}`)
    applyViewportScale(10)
    expect(meta.content).toBe(SHIPPED)
  })
})

describe('a page scale is not a pinch', () => {
  const original = Object.getOwnPropertyDescriptor(window, 'visualViewport')
  const setScale = (scale: number) =>
    Object.defineProperty(window, 'visualViewport', { configurable: true, value: { scale } })
  afterEach(() => {
    if (original) Object.defineProperty(window, 'visualViewport', original)
    else delete (window as { visualViewport?: VisualViewport }).visualViewport
  })

  it('pinchZoomed and userPinchScale divide the page scale out', () => {
    applyViewportScale(150)
    setScale(1.5)
    expect(userPinchScale()).toBe(1)
    expect(pinchZoomed()).toBe(false)
    // A real pinch on top of 150% still counts, so the drawer swipes step aside.
    setScale(2.25)
    expect(pinchZoomed()).toBe(true)
  })

  it('at 100% a scale above 1 is a pinch, as before', () => {
    applyViewportScale(100)
    setScale(1.5)
    expect(userPinchScale()).toBe(1.5)
    expect(pinchZoomed()).toBe(true)
  })
})

describe('a rotation puts a dropped page scale back', () => {
  const original = Object.getOwnPropertyDescriptor(window, 'visualViewport')
  // A stand-in visualViewport whose scale and size the test sets, with real resize
  // events, on a 393x852 portrait screen (points).
  let vv: EventTarget & { scale: number, width: number, height: number }
  // The visible page: its scale and its height in screen points. A keyboard
  // leaves about 400 of the 852; no keyboard leaves about 760.
  const view = (scale: number, heightPts = 760) => {
    vv.scale = scale
    vv.width = 393 / scale
    vv.height = heightPts / scale
  }
  let teardown: () => void
  let writes: string[]
  // Each test may swap how a frame runs; beforeEach puts back "run it now".
  let onFrame: (cb: FrameRequestCallback) => number
  beforeEach(() => {
    onFrame = cb => { cb(0); return 1 }
    vv = Object.assign(new EventTarget(), { scale: 1, width: 393, height: 760 })
    Object.defineProperty(window, 'visualViewport', { configurable: true, value: vv })
    Object.defineProperty(window.screen, 'width', { configurable: true, value: 393 })
    Object.defineProperty(window.screen, 'height', { configurable: true, value: 852 })
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation(cb => onFrame(cb))
    applyViewportScale(150)
    view(1.5)
    teardown = installViewportScaleRotationReapply()
    writes = []
    const set = meta.setAttribute.bind(meta)
    vi.spyOn(meta, 'setAttribute').mockImplementation((name, value) => { writes.push(value); set(name, value) })
  })
  afterEach(() => {
    teardown()
    vi.restoreAllMocks()
    if (original) Object.defineProperty(window, 'visualViewport', original)
    else delete (window as { visualViewport?: VisualViewport }).visualViewport
    delete (window.screen as { width?: number }).width
    delete (window.screen as { height?: number }).height
    document.body.replaceChildren()
  })
  const flush = () => new Promise(r => setTimeout(r, 0))
  const rotate = async () => {
    window.dispatchEvent(new Event('orientationchange'))
    vv.dispatchEvent(new Event('resize'))
    await flush()
  }
  const touch = (type: string, count: number) => {
    const e = new Event(type) as Event & { touches: { length: number } }
    Object.defineProperty(e, 'touches', { value: { length: count } })
    document.dispatchEvent(e)
  }

  it('writes the meta again, ending on the saved scale, when the browser dropped it', async () => {
    view(1)
    await rotate()
    const real = viewportContentFor(SHIPPED, 150)
    expect(writes.length).toBe(2)
    expect(writes[0]).not.toBe(real)
    expect(writes[1]).toBe(real)
    expect(meta.content).toBe(real)
  })

  it('leaves the meta alone when the scale held', async () => {
    await rotate()
    expect(writes).toEqual([])
  })

  it('leaves it alone at 100%, where there is no page scale to keep', async () => {
    applyViewportScale(100)
    await flush()
    writes = []
    view(0.8)
    await rotate()
    expect(writes).toEqual([])
  })

  it('waits for a pinch to end before it checks', async () => {
    view(1)
    touch('touchstart', 2)
    await rotate()
    expect(writes).toEqual([])
    touch('touchend', 0)
    await flush()
    expect(meta.content).toBe(viewportContentFor(SHIPPED, 150))
    expect(writes.length).toBe(2)
  })

  it('waits while the keyboard is open, then checks on the resize the closing keyboard fires', async () => {
    const input = document.createElement('input')
    document.body.appendChild(input)
    input.focus()
    view(1, 400)
    await rotate()
    expect(writes).toEqual([])
    input.blur()
    view(1)
    vv.dispatchEvent(new Event('resize'))
    await flush()
    expect(writes.length).toBe(2)
    expect(meta.content).toBe(viewportContentFor(SHIPPED, 150))
  })

  it('puts the scale back when the keyboard closes with the field still focused (Android Back)', async () => {
    const input = document.createElement('textarea')
    document.body.appendChild(input)
    input.focus()
    view(1, 400)
    await rotate()
    expect(writes).toEqual([])
    // Back hides the keyboard; the textarea keeps focus.
    view(1)
    vv.dispatchEvent(new Event('resize'))
    await flush()
    expect(document.activeElement).toBe(input)
    expect(writes.length).toBe(2)
    expect(meta.content).toBe(viewportContentFor(SHIPPED, 150))
  })

  it('a focused field with no keyboard on screen does not hold the check back', async () => {
    const input = document.createElement('input')
    document.body.appendChild(input)
    input.focus()
    view(1)
    await rotate()
    expect(writes.length).toBe(2)
  })

  it('keeps checking when the first resize still reads the saved scale', async () => {
    // The rotation's first resize: the scale still holds.
    await rotate()
    expect(writes).toEqual([])
    // A later resize in the same rotation: the browser dropped it.
    view(1)
    vv.dispatchEvent(new Event('resize'))
    await flush()
    expect(writes.length).toBe(2)
    expect(meta.content).toBe(viewportContentFor(SHIPPED, 150))
  })

  it('the deadline puts the scale back after a held first resize', async () => {
    vi.useFakeTimers()
    try {
      window.dispatchEvent(new Event('orientationchange'))
      vv.dispatchEvent(new Event('resize'))
      expect(writes).toEqual([])
      view(1)
      vi.advanceTimersByTime(1000 + 20)
      expect(writes.length).toBe(2)
      expect(meta.content).toBe(viewportContentFor(SHIPPED, 150))
    } finally {
      vi.useRealTimers()
    }
  })

  it('does nothing on a resize with no rotation before it', async () => {
    view(1)
    vv.dispatchEvent(new Event('resize'))
    await flush()
    expect(writes).toEqual([])
  })

  it('tries once per rotation, so a browser that refuses the scale is not looped on', async () => {
    view(1)
    await rotate()
    vv.dispatchEvent(new Event('resize'))
    await flush()
    expect(writes.length).toBe(2)
  })

  it('closes the check a moment after a rotation whose resize came first', async () => {
    vi.useFakeTimers()
    try {
      window.dispatchEvent(new Event('orientationchange'))
      vi.advanceTimersByTime(1000)
      // Held at the second look, so a later unrelated drop is not this rotation's.
      view(1)
      vv.dispatchEvent(new Event('resize'))
      expect(writes).toEqual([])
    } finally {
      vi.useRealTimers()
    }
  })

  it('the second look puts the scale back when the browser dropped it late', async () => {
    vi.useFakeTimers()
    try {
      window.dispatchEvent(new Event('orientationchange'))
      view(1)
      // Fake timers own requestAnimationFrame too: the second look, then one frame.
      vi.advanceTimersByTime(1000 + 20)
      expect(writes.length).toBe(2)
      expect(meta.content).toBe(viewportContentFor(SHIPPED, 150))
    } finally {
      vi.useRealTimers()
    }
  })

  it('a Zoom Level change before the restore frame wins over the scale the rotation saw', async () => {
    // Hold the frame, so a tap can land between the two writes.
    let held: FrameRequestCallback | null = null
    onFrame = cb => { held = cb; return 1 }
    view(1)
    await rotate()
    expect(held).not.toBeNull()
    applyViewportScale(175)
    held!(0)
    expect(meta.content).toBe(viewportContentFor(SHIPPED, 175))
  })

  it('stops listening after teardown', async () => {
    teardown()
    view(1)
    await rotate()
    expect(writes).toEqual([])
    teardown = () => {}
  })
})

describe('the ladder', () => {
  it('steps up and down between 100% and 200%', () => {
    expect(stepViewportScale(100, 1)).toBe(110)
    expect(stepViewportScale(130, 1)).toBe(150)
    expect(stepViewportScale(130, -1)).toBe(125)
    expect(stepViewportScale(VIEWPORT_SCALE_MAX, 1)).toBe(VIEWPORT_SCALE_MAX)
    expect(stepViewportScale(VIEWPORT_SCALE_MIN, -1)).toBe(VIEWPORT_SCALE_MIN)
  })

  it('clamps a typed or stored value', () => {
    expect(clampViewportScale(NaN)).toBe(VIEWPORT_SCALE_MIN)
    expect(clampViewportScale(130.4)).toBe(130)
    expect(clampViewportScale(500)).toBe(VIEWPORT_SCALE_MAX)
  })
})
