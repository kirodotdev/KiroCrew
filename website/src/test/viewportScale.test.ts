import { describe, it, expect, beforeEach, afterEach } from 'vitest'
import {
  applyViewportScale, clampViewportScale, stepViewportScale, viewportContentFor, pageScale, userPinchScale,
  __resetViewportScaleForTests, VIEWPORT_SCALE_MAX, VIEWPORT_SCALE_MIN,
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
    expect(pageScale()).toBe(1.5)
    setScale(1.5)
    expect(userPinchScale()).toBe(1)
    expect(pinchZoomed()).toBe(false)
    // A real pinch on top of 150% still counts, so the drawer swipes step aside.
    setScale(2.25)
    expect(pinchZoomed()).toBe(true)
  })

  it('at 100% a scale above 1 is a pinch, as before', () => {
    applyViewportScale(100)
    expect(pageScale()).toBe(1)
    setScale(1.5)
    expect(pinchZoomed()).toBe(true)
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
