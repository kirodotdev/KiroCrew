import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useLayoutEffect } from 'react'
import { act, cleanup, renderHook } from '@testing-library/react'
import { useKeyboardDockMotion } from './useKeyboardDockMotion'

const motion = vi.hoisted(() => ({
  touch: true, reduced: false,
  animations: [] as { stop: ReturnType<typeof vi.fn>; finish: () => void }[],
}))
vi.mock('./useIsTouchDevice', () => ({ useIsTouchDevice: () => motion.touch }))
vi.mock('framer-motion', async importOriginal => ({
  ...await importOriginal<typeof import('framer-motion')>(),
  useReducedMotion: () => motion.reduced,
  animate: (value: { set: (n: number) => void }, target: number, options: { onComplete: () => void }) => {
    const controls = { stop: vi.fn(), finish: () => { value.set(target); options.onComplete() } }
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

describe('keyboard dock presentation follows discrete viewport changes', () => {
  let originalViewport: PropertyDescriptor | undefined
  let originalWidth: PropertyDescriptor | undefined
  let viewport: EventTarget & { height: number; offsetTop: number; scale: number }
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-11-30T20:00:00Z'))
    motion.touch = true
    motion.reduced = false
    motion.animations = []
    LayoutObserver.instances = []
    vi.stubGlobal('ResizeObserver', LayoutObserver)
    originalViewport = Object.getOwnPropertyDescriptor(window, 'visualViewport')
    originalWidth = Object.getOwnPropertyDescriptor(document.documentElement, 'clientWidth')
    viewport = Object.assign(new EventTarget(), { height: 659, offsetTop: 0, scale: 1 })
    Object.defineProperty(window, 'visualViewport', { configurable: true, value: viewport })
    Object.defineProperty(document.documentElement, 'clientWidth', { configurable: true, value: 390 })
  })
  afterEach(() => {
    cleanup()
    document.body.replaceChildren()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
    if (originalViewport) Object.defineProperty(window, 'visualViewport', originalViewport)
    else delete (window as { visualViewport?: VisualViewport }).visualViewport
    if (originalWidth) Object.defineProperty(document.documentElement, 'clientWidth', originalWidth)
    else delete (document.documentElement as { clientWidth?: number }).clientWidth
    vi.useRealTimers()
  })
  const frame = () => act(() => vi.advanceTimersToNextFrame())
  function mount() {
    const box = document.createElement('div')
    const field = document.createElement('textarea')
    box.append(field)
    document.body.append(box)
    field.focus()
    let bottom = 659
    const offset = { current: 0 }
    const ref = { current: box }
    vi.spyOn(box, 'getBoundingClientRect').mockImplementation(() => DOMRect.fromRect({ y: bottom + offset.current - 134, height: 134 }))
    const view = renderHook(({ lift }) => {
      useLayoutEffect(() => { box.style.paddingBottom = `${4 + lift}px` }, [lift])
      useKeyboardDockMotion(ref, lift, offset)
    }, { initialProps: { lift: 0 } })
    frame()
    return { ...view, box, field, offset, layout: (value: number) => { bottom = value },
      resized: () => act(() => LayoutObserver.instances.forEach(observer => observer.deliver(box))) }
  }
  function viewportHeight(height: number) {
    act(() => { viewport.height = height; viewport.dispatchEvent(new Event('resize')) })
    frame()
  }

  it('animates opening, closing, and reopening, without restarting for compensating layout changes', () => {
    const view = mount()
    for (let cycle = 0; cycle < 2; cycle++) {
      act(() => view.field.focus())
      // Moving the box can leave tiny rounding differences in its position.
      // Those differences must not stop the next keyboard animation.
      if (cycle === 1) view.layout(659.00001)
      viewportHeight(394)
      view.rerender({ lift: 265 })
      expect(view.offset.current).toBe(265)
      expect(view.box.style.translate).toBe('0px 265px')
      expect(motion.animations).toHaveLength(cycle * 2 + 1)
      view.layout(394)
      view.rerender({ lift: 0 })
      view.resized()
      expect(motion.animations).toHaveLength(cycle * 2 + 1)
      act(() => motion.animations.at(-1)!.finish())
      expect(view.offset.current).toBe(0)
      act(() => view.field.blur())
      viewportHeight(659)
      view.layout(659)
      view.resized()
      expect(view.offset.current).toBe(-265)
      expect(motion.animations).toHaveLength(cycle * 2 + 2)
      act(() => motion.animations.at(-1)!.finish())
      expect(view.box.style.translate).toBe('')
    }
  })

  it('follows small native animation steps directly', () => {
    const view = mount()
    for (const height of [630, 600, 570, 540, 510, 480, 450, 420, 394]) {
      viewportHeight(height)
      view.rerender({ lift: 659 - height })
      expect(view.offset.current).toBe(0)
    }
    expect(motion.animations).toHaveLength(0)
  })

  it.each(['desktop', 'reduced motion'])('keeps %s immediate', mode => {
    motion.touch = mode !== 'desktop'
    motion.reduced = mode === 'reduced motion'
    const view = mount()
    viewportHeight(394)
    view.rerender({ lift: 265 })
    expect(view.offset.current).toBe(0)
    expect(motion.animations).toHaveLength(0)
  })

  it('cancels motion on zoom and releases its translation and observers on unmount', () => {
    const view = mount()
    viewportHeight(394)
    view.rerender({ lift: 265 })
    const opening = motion.animations[0]
    act(() => { viewport.scale = 2; viewport.dispatchEvent(new Event('resize')) })
    frame()
    expect(opening.stop).toHaveBeenCalled()
    expect(view.offset.current).toBe(0)
    view.unmount()
    expect(view.box.style.translate).toBe('')
    expect(LayoutObserver.instances.every(observer => observer.targets.size === 0)).toBe(true)
  })

  it('cancels an in-flight keyboard transition on width changes', () => {
    const view = mount()
    viewportHeight(394)
    view.rerender({ lift: 265 })
    const opening = motion.animations[0]
    Object.defineProperty(document.documentElement, 'clientWidth', { configurable: true, value: 844 })
    view.resized()
    expect(opening.stop).toHaveBeenCalled()
    expect(view.offset.current).toBe(0)
  })
})
