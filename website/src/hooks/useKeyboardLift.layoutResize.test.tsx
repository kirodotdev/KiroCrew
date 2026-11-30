import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, renderHook } from '@testing-library/react'
import { useKeyboardLift } from './useKeyboardLift'

class LayoutObserver {
  static instances: LayoutObserver[] = []
  targets = new Set<Element>()
  disconnect = vi.fn(() => this.targets.clear())
  constructor(private callback: ResizeObserverCallback) { LayoutObserver.instances.push(this) }
  observe(target: Element) { this.targets.add(target) }
  unobserve(target: Element) { this.targets.delete(target) }
  deliver(target: Element) {
    if (this.targets.has(target)) this.callback([], this as unknown as ResizeObserver)
  }
}

describe('keyboard lift follows the layout after the visual viewport settles', () => {
  let originalViewport: PropertyDescriptor | undefined
  let viewport: EventTarget & { height: number; offsetTop: number; scale: number }

  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-11-29T12:00:00Z'))
    LayoutObserver.instances = []
    vi.stubGlobal('ResizeObserver', LayoutObserver)
    originalViewport = Object.getOwnPropertyDescriptor(window, 'visualViewport')
    viewport = Object.assign(new EventTarget(), { height: 659, offsetTop: 0, scale: 1 })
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
  function focusedBox(reduceViewport = true, visualOffset?: { current: number }) {
    const pane = document.createElement('section')
    const dock = document.createElement('div')
    const box = document.createElement('div')
    const field = document.createElement('textarea')
    pane.append(dock)
    dock.append(box)
    box.append(field)
    document.body.append(pane)
    field.focus()
    let bottom = 659
    const read = vi.spyOn(box, 'getBoundingClientRect').mockImplementation(() => DOMRect.fromRect({ y: bottom + (visualOffset?.current ?? 0) - 134, height: 134 }))
    const ref = { current: box }
    const view = renderHook(({ enabled }) => useKeyboardLift(ref, enabled, visualOffset), { initialProps: { enabled: true } })
    frame()
    expect(view.result.current).toBe(0)
    if (reduceViewport) {
      act(() => { viewport.height = 394; viewport.dispatchEvent(new Event('resize')) })
      frame()
      frame() // Finish the scheduled measurements before changing the layout.
      expect(view.result.current).toBe(265)
    }
    return { ...view, pane, box, field, read, moveBottom: (value: number) => { bottom = value } }
  }
  function deliverResize(target: Element) {
    act(() => LayoutObserver.instances.forEach(observer => observer.deliver(target)))
  }

  it('replays the later window-only layout shrink while focus stays, without ResizeObserver', () => {
    vi.stubGlobal('ResizeObserver', undefined)
    const box = focusedBox()
    const viewportEvent = vi.spyOn(viewport, 'dispatchEvent')
    for (const bottom of [621, 583, 545, 484, 461, 421, 413, 408, 401, 399, 398, 396, 395, 394]) {
      box.moveBottom(bottom)
      act(() => window.dispatchEvent(new Event('resize')))
      frame()
      expect(box.result.current).toBe(bottom - 394)
      expect(document.activeElement).toBe(box.field)
    }
    expect(viewportEvent).not.toHaveBeenCalled()
  })

  it('clears stale padding when a layout ancestor shrinks after the last window resize', () => {
    const box = focusedBox()
    act(() => window.dispatchEvent(new Event('resize')))
    frame() // The page still has its old height.
    expect(box.result.current).toBe(265)
    box.moveBottom(394)
    box.read.mockClear()
    act(() => {
      LayoutObserver.instances.forEach(observer => observer.deliver(box.pane))
      // This layout is about to be painted, so the lift must already match.
      expect(box.result.current).toBe(0)
    })
    expect(box.result.current).toBe(0)
    expect(document.activeElement).toBe(box.field)
  })

  it('keeps lift for a visual-only shrink and subtracts native pan', () => {
    const box = focusedBox()
    deliverResize(box.pane)
    frame()
    expect(box.result.current).toBe(265)
    act(() => { viewport.offsetTop = 165; viewport.dispatchEvent(new Event('scroll')) })
    frame()
    frame()
    expect(box.result.current).toBe(100)
    act(() => { viewport.offsetTop = 265; viewport.dispatchEvent(new Event('scroll')) })
    frame()
    expect(box.result.current).toBe(0)
  })

  it('coalesces viewport and window notifications into one read per frame', () => {
    const box = focusedBox()
    box.read.mockClear()
    act(() => {
      for (let i = 0; i < 10; i++) {
        window.dispatchEvent(new Event('resize'))
        viewport.dispatchEvent(new Event('scroll'))
      }
    })
    expect(box.read).not.toHaveBeenCalled()
    frame()
    expect(box.read).toHaveBeenCalledTimes(1)
    expect(box.result.current).toBe(265)
  })

  it('commits every animation step before the layout observer returns', () => {
    const box = focusedBox()
    for (const bottom of [641, 605, 567, 473.984375, 438, 417, 406, 400, 397, 396, 395, 394]) {
      box.moveBottom(bottom)
      act(() => {
        LayoutObserver.instances.forEach(observer => observer.deliver(box.pane))
        expect(box.result.current).toBe(Math.max(0, Math.round(bottom - 394)))
      })
      expect(document.activeElement).toBe(box.field)
    }
    frame()
    expect(box.result.current).toBe(0)
  })

  it('cancels a pending frame update even when the rendered lift is already correct', () => {
    const box = focusedBox(false)
    act(() => {
      viewport.height = 394
      viewport.dispatchEvent(new Event('resize'))
      vi.advanceTimersToNextFrame() // Queue the old lift, but leave it uncommitted.
      box.moveBottom(394)
      LayoutObserver.instances.forEach(observer => observer.deliver(box.pane))
      expect(box.result.current).toBe(0)
    })
    expect(box.result.current).toBe(0)
    frame()
    expect(box.result.current).toBe(0)
  })

  it('observes only while focused and releases observers and queued reads when disabled', () => {
    const box = focusedBox()
    expect(LayoutObserver.instances.some(observer => observer.targets.has(box.pane))).toBe(true)
    act(() => box.field.blur())
    frame()
    frame()
    expect(box.result.current).toBe(0)
    expect(LayoutObserver.instances.every(observer => observer.targets.size === 0)).toBe(true)
    act(() => box.field.focus())
    frame()
    frame()
    expect(box.result.current).toBe(265)
    deliverResize(box.pane)
    box.rerender({ enabled: false })
    box.read.mockClear()
    act(() => window.dispatchEvent(new Event('resize')))
    deliverResize(box.pane)
    frame()
    expect(box.read).not.toHaveBeenCalled()
    expect(box.result.current).toBe(0)
    expect(LayoutObserver.instances.every(observer => observer.targets.size === 0)).toBe(true)
  })

  it('excludes presentation motion while correcting a late layout shrink', () => {
    const offset = { current: 0 }
    const box = focusedBox(true, offset)
    offset.current = 265
    deliverResize(box.box)
    expect(box.result.current).toBe(265)
    box.moveBottom(394)
    deliverResize(box.pane)
    expect(box.result.current).toBe(0)
    offset.current = 100
    deliverResize(box.box)
    expect(box.result.current).toBe(0)
    offset.current = 0
    frame()
    expect(box.result.current).toBe(0)
  })
})
