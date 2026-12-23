import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, renderHook } from '@testing-library/react'
import { useKeyboardChatViewport } from './useKeyboardChatViewport'
import { applyViewportScale, __resetViewportScaleForTests } from '../utils/viewportScale'

const motion = vi.hoisted(() => ({
  touch: true, reduced: false,
  animations: [] as { stop: ReturnType<typeof vi.fn>; move: (n: number) => void; finish: () => void }[],
}))
vi.mock('./useIsTouchDevice', () => ({ useIsTouchDevice: () => motion.touch }))
vi.mock('framer-motion', async importOriginal => ({
  ...await importOriginal<typeof import('framer-motion')>(),
  useReducedMotion: () => motion.reduced,
  animate: (value: { set: (n: number) => void }, target: number, options: { onComplete: () => void }) => {
    let stopped = false
    const controls = {
      stop: vi.fn(() => { stopped = true }),
      move: (n: number) => { if (!stopped) value.set(n) },
      finish: () => { if (!stopped) { stopped = true; value.set(target); options.onComplete() } },
    }
    motion.animations.push(controls)
    return controls
  },
}))

class LayoutObserver {
  static instances: LayoutObserver[] = []
  targets = new Set<Element>()
  constructor(private callback: ResizeObserverCallback) { LayoutObserver.instances.push(this) }
  observe(target: Element) { this.targets.add(target) }
  disconnect() { this.targets.clear() }
  deliver(target: Element) { if (this.targets.has(target)) this.callback([], this as unknown as ResizeObserver) }
}

describe('shared chat keyboard viewport', () => {
  let originalViewport: PropertyDescriptor | undefined
  let viewport: EventTarget & { width: number; height: number; offsetTop: number; scale: number }
  let orientation: EventTarget & { type: string; angle: number }
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-11-30T20:00:00Z'))
    motion.touch = true
    motion.reduced = false
    motion.animations = []
    LayoutObserver.instances = []
    vi.stubGlobal('ResizeObserver', LayoutObserver)
    orientation = Object.assign(new EventTarget(), { type: 'portrait-primary', angle: 0 })
    vi.stubGlobal('screen', { orientation })
    originalViewport = Object.getOwnPropertyDescriptor(window, 'visualViewport')
    viewport = Object.assign(new EventTarget(), { width: 390, height: 659, offsetTop: 0, scale: 1 })
    Object.defineProperty(window, 'visualViewport', { configurable: true, value: viewport })
  })
  afterEach(() => {
    cleanup()
    document.body.replaceChildren()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
    if (originalViewport) Object.defineProperty(window, 'visualViewport', originalViewport)
    else delete (window as { visualViewport?: VisualViewport }).visualViewport
    vi.useRealTimers()
  })
  const frame = () => act(() => vi.advanceTimersToNextFrame())
  function mount(focusNow = true) {
    const outer = document.createElement('div')
    const inner = document.createElement('div')
    const field = document.createElement('textarea')
    inner.append(field)
    outer.append(inner)
    document.body.append(outer)
    let naturalHeight = 617
    let width = 390
    vi.spyOn(outer, 'getBoundingClientRect').mockImplementation(() => DOMRect.fromRect({ y: 42, height: naturalHeight, width }))
    vi.spyOn(inner, 'getBoundingClientRect').mockImplementation(() => DOMRect.fromRect({ y: 42, height: parseFloat(inner.style.height) || naturalHeight, width }))
    const slot = { current: outer }
    const pane = { current: inner }
    const view = renderHook(() => useKeyboardChatViewport(slot, pane))
    if (focusNow) {
      act(() => field.focus())
      frame()
    }
    return { ...view, outer, inner, field, height: () => inner.getBoundingClientRect().height, resize: (h: number, w = width) => {
      naturalHeight = h
      width = w
      act(() => LayoutObserver.instances.forEach(observer => observer.deliver(outer)))
    } }
  }
  function viewportHeight(height: number) {
    act(() => { viewport.height = height; viewport.dispatchEvent(new Event('resize')) })
    frame()
  }
  const finishMotion = () => act(() => motion.animations.at(-1)?.finish())
  function rotate(view: ReturnType<typeof mount>, landscape: boolean, viewportH: number, slotH: number, layoutFirst: boolean) {
    orientation.type = landscape ? 'landscape-primary' : 'portrait-primary'
    orientation.angle = landscape ? 90 : 0
    const width = landscape ? 844 : 390
    const viewportResize = () => { viewport.width = width; viewportHeight(viewportH) }
    if (layoutFirst) { view.resize(slotH, width); viewportResize() }
    else { viewportResize(); view.resize(slotH, width) }
    act(() => orientation.dispatchEvent(new Event('change')))
    frame()
    finishMotion()
  }

  for (const reduced of [false, true]) {
    for (const layoutFirst of [false, true]) {
      const events = layoutFirst ? 'layout first' : 'viewport first'
      it(`restores portrait after rotating with an open keyboard for three cycles (${events}, reduced=${reduced})`, () => {
        motion.reduced = reduced
        const view = mount()
        for (let cycle = 0; cycle < 3; cycle++) {
          act(() => view.field.focus())
          viewportHeight(394)
          view.resize(352)
          finishMotion()
          const portraitGap = 352 - view.height()
          rotate(view, true, 200, 158, layoutFirst)
          const landscapeGap = 158 - view.height()
          act(() => view.field.blur())
          viewportHeight(350)
          view.resize(308)
          finishMotion()
          const closedLandscape = view.height()
          // The width can turn back before the visible height catches up.
          rotate(view, false, 350, 617, layoutFirst)
          const returningPortrait = view.height()
          viewportHeight(659)
          finishMotion()
          expect({ cycle, portraitGap, landscapeGap, closedLandscape, returningPortrait, restoredPortrait: view.height() }).toEqual({
            cycle, portraitGap: 20, landscapeGap: 0, closedLandscape: 308, returningPortrait: 617, restoredPortrait: 617,
          })
        }
      })

      it(`restores portrait after repeated landscape focus and blur (${events}, reduced=${reduced})`, () => {
        motion.reduced = reduced
        const view = mount(false)
        for (let cycle = 0; cycle < 3; cycle++) {
          rotate(view, true, 350, 308, layoutFirst)
          act(() => view.field.focus())
          frame()
          viewportHeight(200)
          view.resize(158)
          finishMotion()
          const landscapeGap = 158 - view.height()
          act(() => view.field.blur())
          viewportHeight(350)
          view.resize(308)
          finishMotion()
          const closedLandscape = view.height()
          rotate(view, false, 350, 617, layoutFirst)
          const returningPortrait = view.height()
          viewportHeight(659)
          finishMotion()
          expect({ cycle, landscapeGap, closedLandscape, returningPortrait, restoredPortrait: view.height() }).toEqual({
            cycle, landscapeGap: 0, closedLandscape: 308, returningPortrait: 617, restoredPortrait: 617,
          })
        }
      })
    }
  }

  it('keeps the shared pane at its old height until each opening or closing tween advances', () => {
    const view = mount()
    for (let cycle = 0; cycle < 2; cycle++) {
      const before = motion.animations.length
      act(() => view.field.focus())
      viewportHeight(394)
      expect(view.inner.style.height).toBe('617px')
      expect(motion.animations).toHaveLength(before + 1)
      act(() => motion.animations.at(-1)!.move(480))
      view.resize(352)
      expect(view.inner.style.height).toBe('480px')
      expect(motion.animations).toHaveLength(before + 1)
      act(() => motion.animations.at(-1)!.finish())
      expect(view.inner.style.height).toBe('332px')
      act(() => view.field.blur())
      viewportHeight(659) // The page still has its keyboard-open height.
      expect(view.inner.style.height).toBe('332px')
      const closing = motion.animations.at(-1)!
      expect(motion.animations).toHaveLength(before + 2)
      act(() => closing.move(340))
      view.resize(617)
      expect(view.inner.style.height).toBe('340px')
      expect(closing.stop).toHaveBeenCalled()
      expect(motion.animations).toHaveLength(before + 3)
      act(() => motion.animations.at(-1)!.finish())
      expect(view.inner.style.height).toBe('617px')
    }
  })

  it('follows native small steps without a second animation', () => {
    const view = mount()
    for (const height of [630, 600, 570, 540, 510, 480, 450, 420, 394]) {
      viewportHeight(height)
      expect(view.inner.style.height).toBe(`${height - 42 - (659 - height > 80 ? 20 : 0)}px`)
    }
    expect(motion.animations).toHaveLength(0)
  })

  it('applies reduced motion immediately while retaining a shared viewport', () => {
    motion.reduced = true
    const view = mount()
    viewportHeight(394)
    expect(view.inner.style.height).toBe('332px')
    expect(motion.animations).toHaveLength(0)
  })

  it('leaves desktop layout to the existing shell', () => {
    motion.touch = false
    const view = mount()
    viewportHeight(394)
    expect(view.result.current).toBe(false)
    expect(view.inner.style.height).toBe('')
  })

  it('accounts for native pan and recovers after pinch zoom ends', () => {
    motion.reduced = true
    const view = mount()
    viewport.offsetTop = 165
    viewportHeight(394)
    expect(view.inner.style.height).toBe('497px')
    viewport.scale = 2
    viewport.width = 195
    viewportHeight(200)
    expect(view.inner.style.height).toBe('')
    viewport.scale = 1
    viewport.width = 390
    viewport.offsetTop = 0
    viewportHeight(394)
    expect(view.inner.style.height).toBe('332px')
  })

  it('keeps tracking the keyboard at a Zoom Level page scale, which is not a pinch', () => {
    const meta = document.createElement('meta')
    meta.name = 'viewport'
    meta.content = 'width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no'
    document.head.appendChild(meta)
    __resetViewportScaleForTests()
    applyViewportScale(150)
    try {
      motion.reduced = true
      const view = mount()
      viewport.scale = 1.5
      viewport.offsetTop = 165
      viewportHeight(394)
      expect(view.inner.style.height).not.toBe('')
      // A pinch on top of the page scale still hands the view back to the browser.
      viewport.scale = 3
      viewportHeight(200)
      expect(view.inner.style.height).toBe('')
    } finally {
      __resetViewportScaleForTests()
      meta.remove()
    }
  })

  it('keeps the pane above the keyboard when a rotation dropped the browser scale below Zoom Level', () => {
    // At 150% a rotation with the keyboard open can leave visualViewport.scale at 1
    // until the page scale is written back. That is not a pinch.
    const meta = document.createElement('meta')
    meta.name = 'viewport'
    meta.content = 'width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no'
    document.head.appendChild(meta)
    __resetViewportScaleForTests()
    applyViewportScale(150)
    try {
      motion.reduced = true
      const view = mount()
      viewport.scale = 1
      viewport.offsetTop = 165
      viewportHeight(394)
      expect(view.inner.style.height).toBe('497px')
    } finally {
      __resetViewportScaleForTests()
      meta.remove()
    }
  })

  it('uses the page height after blur even if the visible viewport has not expanded', () => {
    motion.reduced = true
    const view = mount()
    viewportHeight(394)
    view.resize(352)
    act(() => view.field.blur())
    view.resize(617)
    frame()
    expect(view.height()).toBe(617)
    const button = document.createElement('button')
    view.inner.append(button)
    act(() => button.focus())
    frame()
    expect(view.height()).toBe(617)
  })

  for (const reduced of [false, true]) {
    it(`clears the gap after blur even when the page stays shorter for three cycles (reduced=${reduced})`, () => {
      motion.reduced = reduced
      const view = mount()
      for (let cycle = 0; cycle < 3; cycle++) {
        act(() => view.field.focus())
        viewportHeight(394)
        view.resize(352)
        finishMotion()
        expect(view.height()).toBe(332)
        act(() => view.field.blur())
        viewportHeight(659)
        finishMotion()
        expect(view.height()).toBe(352)
        // Browser chrome can leave a different resting height after rotation.
        view.resize(500)
        finishMotion()
        expect(view.height()).toBe(500)
      }
    })
  }

  for (const focusButton of [false, true]) {
    it(`animates blur before the keyboard resizes (focus button=${focusButton})`, () => {
      const view = mount()
      viewportHeight(394)
      finishMotion()
      expect(view.height()).toBe(332)
      if (focusButton) {
        const button = document.createElement('button')
        view.inner.append(button)
        act(() => button.focus())
      } else {
        act(() => view.field.blur())
      }
      frame()
      expect(view.height()).toBe(332)
      expect(motion.animations).toHaveLength(2)
      act(() => motion.animations.at(-1)!.move(480))
      expect(view.height()).toBe(480)
      viewportHeight(659)
      finishMotion()
      expect(view.height()).toBe(617)
    })
  }

  it('updates the gap on screen orientation events before the viewport resizes', () => {
    motion.reduced = true
    const view = mount()
    viewportHeight(394)
    expect(view.height()).toBe(332)
    orientation.type = 'landscape-primary'
    act(() => orientation.dispatchEvent(new Event('change')))
    frame()
    expect(view.height()).toBe(352)
    orientation.type = 'portrait-primary'
    act(() => orientation.dispatchEvent(new Event('change')))
    frame()
    expect(view.height()).toBe(332)
  })

  it('uses the legacy orientation angle when the screen orientation API is missing', () => {
    motion.reduced = true
    vi.stubGlobal('screen', { width: 390, height: 844 })
    vi.stubGlobal('orientation', 0)
    const view = mount()
    viewportHeight(394)
    expect(view.height()).toBe(332)
    vi.stubGlobal('orientation', 90)
    act(() => window.dispatchEvent(new Event('orientationchange')))
    frame()
    expect(view.height()).toBe(352)
    vi.stubGlobal('orientation', 0)
    act(() => window.dispatchEvent(new Event('orientationchange')))
    frame()
    expect(view.height()).toBe(332)
  })

  it('keeps the keyboard gap when only the pane width changes, then releases it on close', () => {
    motion.reduced = true
    const view = mount()
    viewportHeight(394)
    view.resize(352)
    for (const width of [300, 390]) {
      view.resize(352, width)
      expect(view.inner.style.height).toBe('332px')
    }
    act(() => view.field.blur())
    viewportHeight(659)
    expect(view.inner.style.height).toBe('352px')
    view.resize(617)
    expect(view.inner.style.height).toBe('617px')
  })

  it('adds no keyboard gap when the device rotates before the first focus', () => {
    motion.reduced = true
    const view = mount(false)
    orientation.type = 'landscape-primary'
    viewport.width = 844
    viewport.height = 350
    view.resize(308, 844)
    act(() => view.field.focus())
    frame()
    expect(view.inner.style.height).toBe('308px')
    viewportHeight(200)
    expect(view.inner.style.height).toBe('158px')
  })

  it('cancels motion after a viewport width change reaches the layout and releases height on unmount', () => {
    const view = mount()
    viewportHeight(394)
    const opening = motion.animations[0]
    orientation.type = 'landscape-primary'
    viewport.width = 844
    viewportHeight(394)
    view.resize(352, 844)
    expect(opening.stop).toHaveBeenCalled()
    expect(view.inner.style.height).toBe('352px')
    view.unmount()
    expect(view.inner.style.height).toBe('')
    expect(LayoutObserver.instances.every(observer => observer.targets.size === 0)).toBe(true)
  })
})
