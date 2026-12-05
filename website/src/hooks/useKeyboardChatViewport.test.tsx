import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, renderHook } from '@testing-library/react'
import { useKeyboardChatViewport } from './useKeyboardChatViewport'

const motion = vi.hoisted(() => ({
  touch: true, reduced: false,
  animations: [] as { stop: ReturnType<typeof vi.fn>; move: (n: number) => void; finish: () => void }[],
}))
vi.mock('./useIsTouchDevice', () => ({ useIsTouchDevice: () => motion.touch }))
vi.mock('framer-motion', async importOriginal => ({
  ...await importOriginal<typeof import('framer-motion')>(),
  useReducedMotion: () => motion.reduced,
  animate: (value: { set: (n: number) => void }, target: number, options: { onComplete: () => void }) => {
    const controls = { stop: vi.fn(), move: (n: number) => value.set(n), finish: () => { value.set(target); options.onComplete() } }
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
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-11-30T20:00:00Z'))
    motion.touch = true
    motion.reduced = false
    motion.animations = []
    LayoutObserver.instances = []
    vi.stubGlobal('ResizeObserver', LayoutObserver)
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
    return { ...view, outer, inner, field, resize: (h: number, w = width) => {
      naturalHeight = h
      width = w
      act(() => LayoutObserver.instances.forEach(observer => observer.deliver(outer)))
    } }
  }
  function viewportHeight(height: number) {
    act(() => { viewport.height = height; viewport.dispatchEvent(new Event('resize')) })
    frame()
  }

  it('keeps the shared pane at its old height until each opening or closing tween advances', () => {
    const view = mount()
    for (let cycle = 0; cycle < 2; cycle++) {
      act(() => view.field.focus())
      viewportHeight(394)
      expect(view.inner.style.height).toBe('617px')
      expect(motion.animations).toHaveLength(cycle * 2 + 1)
      act(() => motion.animations.at(-1)!.move(480))
      view.resize(352)
      expect(view.inner.style.height).toBe('480px')
      expect(motion.animations).toHaveLength(cycle * 2 + 1)
      act(() => motion.animations.at(-1)!.finish())
      expect(view.inner.style.height).toBe('332px')
      act(() => view.field.blur())
      viewportHeight(659) // The page still has its keyboard-open height.
      expect(view.inner.style.height).toBe('332px')
      view.resize(617)
      expect(view.inner.style.height).toBe('332px')
      expect(motion.animations).toHaveLength(cycle * 2 + 2)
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
    viewportHeight(200)
    expect(view.inner.style.height).toBe('')
    viewport.scale = 1
    viewport.offsetTop = 0
    viewportHeight(394)
    expect(view.inner.style.height).toBe('332px')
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
    expect(view.inner.style.height).toBe('332px')
    view.resize(617)
    expect(view.inner.style.height).toBe('617px')
  })

  it('adds no keyboard gap when the device rotates before the first focus', () => {
    motion.reduced = true
    const view = mount(false)
    viewport.width = 844
    viewport.height = 350
    view.resize(308, 844)
    act(() => view.field.focus())
    frame()
    expect(view.inner.style.height).toBe('308px')
    viewportHeight(200)
    expect(view.inner.style.height).toBe('138px')
  })

  it('cancels motion after a viewport width change reaches the layout and releases height on unmount', () => {
    const view = mount()
    viewportHeight(394)
    const opening = motion.animations[0]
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
