/** The reader's own scroll ends a waiting jump, a nudge does not (useEndJumpOnScroll, useReaderScrollBy, wired by ChatPage). */
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest'
import { renderHook } from '@testing-library/react'

import { JUMP_CANCEL_GESTURE_GAP_MS, JUMP_CANCEL_SCROLL_PX, useEndJumpOnScroll, useReaderScrollBy } from '../pages/chat/page/useEndJumpOnScroll'

const made: HTMLElement[] = []
function scroller() {
  const el = document.createElement('div')
  document.body.appendChild(el)
  made.push(el)
  return el
}
const wheel = (el: HTMLElement, deltaY: number, ctrlKey = false) => {
  const e = new WheelEvent('wheel', { deltaY, bubbles: true })
  // The test DOM's WheelEvent drops modifier keys from its init dict.
  Object.defineProperty(e, 'ctrlKey', { value: ctrlKey })
  el.dispatchEvent(e)
}
const touch = (el: HTMLElement, type: string, y?: number) => {
  const e = new Event(type, { bubbles: true })
  Object.defineProperty(e, 'touches', { value: y == null ? [] : [{ clientY: y }] })
  el.dispatchEvent(e)
}
function mountScroller() {
  const el = scroller()
  const end = vi.fn()
  const view = renderHook(({ active }) => useEndJumpOnScroll(active, el, end), { initialProps: { active: true } })
  return { el, end, view }
}

// The gate counts a gesture by `Date.now()`; every test runs on a pinned clock
// so a slow worker never splits one gesture into two.
const T0 = 1_000_000
beforeEach(() => { vi.useFakeTimers(); vi.setSystemTime(T0) })
afterEach(() => { vi.useRealTimers(); for (const el of made.splice(0)) el.remove() })

describe('useEndJumpOnScroll', () => {
  it('ends the jump on a deliberate wheel scroll, a touch swipe and the scroll keys', () => {
    for (const act of [
      (el: HTMLElement) => wheel(el, -100),
      (el: HTMLElement) => { touch(el, 'touchstart', 400); touch(el, 'touchmove', 460) },
      (el: HTMLElement) => el.dispatchEvent(new KeyboardEvent('keydown', { key: 'PageUp', bubbles: true })),
      (el: HTMLElement) => el.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true })),
    ]) {
      const { el, end } = mountScroller()
      act(el)
      expect(end).toHaveBeenCalledTimes(1)
    }
  })

  it('moves to a new scroller when the transcript remounts while the jump waits', () => {
    const old = scroller()
    const end = vi.fn()
    const view = renderHook(({ el }) => useEndJumpOnScroll(true, el, end), { initialProps: { el: old as HTMLElement } })
    const next = scroller()
    view.rerender({ el: next })
    wheel(old, -200)
    expect(end).not.toHaveBeenCalled()
    wheel(next, -200)
    expect(end).toHaveBeenCalledTimes(1)
  })

  it('leaves Ctrl+wheel (browser zoom, trackpad pinch) alone, and a plain wheel after it still ends the jump', () => {
    const { el, end } = mountScroller()
    wheel(el, -200, true)
    wheel(el, 200, true)
    expect(end).not.toHaveBeenCalled()
    el.dispatchEvent(new KeyboardEvent('keydown', { key: 'PageUp', bubbles: true }))
    expect(end).toHaveBeenCalledTimes(1)
    const b = mountScroller()
    wheel(b.el, -200, true)
    wheel(b.el, -100)
    expect(b.end).toHaveBeenCalledTimes(1)
  })

  it('lets a nudge pass: trackpad jitter, a small wheel delta and a touch that moves a few px', () => {
    const { el, end } = mountScroller()
    for (const d of [2, -3, 4, -2, 5, 3]) wheel(el, d)
    expect(end).not.toHaveBeenCalled()
    const b = mountScroller()
    wheel(b.el, -(JUMP_CANCEL_SCROLL_PX - 1))
    expect(b.end).not.toHaveBeenCalled()
    const c = mountScroller()
    touch(c.el, 'touchstart', 400); touch(c.el, 'touchmove', 406); touch(c.el, 'touchmove', 412); touch(c.el, 'touchend')
    expect(c.end).not.toHaveBeenCalled()
  })

  it('ends the jump once one gesture adds up past the threshold, a touch drag included', () => {
    const { el, end } = mountScroller()
    touch(el, 'touchstart', 400)
    touch(el, 'touchmove', 420)
    expect(end).not.toHaveBeenCalled()
    touch(el, 'touchmove', 400 + JUMP_CANCEL_SCROLL_PX)
    expect(end).toHaveBeenCalledTimes(1)
  })

  it('counts each touch drag on its own, so two short drags do not add up', () => {
    const { el, end } = mountScroller()
    touch(el, 'touchstart', 400); touch(el, 'touchmove', 430); touch(el, 'touchend')
    touch(el, 'touchstart', 400); touch(el, 'touchmove', 430); touch(el, 'touchend')
    expect(end).not.toHaveBeenCalled()
  })

  it('leaves the jump alone on a key a control in a row takes (Space on a button, any key in a field); Page Down on a button and a scroll key on the transcript still end it', () => {
    const { el, end } = mountScroller()
    const copy = document.createElement('button')
    const field = document.createElement('textarea')
    el.append(copy, field)
    copy.dispatchEvent(new KeyboardEvent('keydown', { key: ' ', bubbles: true }))
    for (const key of [' ', 'ArrowDown', 'End', 'PageDown']) field.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true }))
    expect(end).not.toHaveBeenCalled()
    copy.dispatchEvent(new KeyboardEvent('keydown', { key: 'PageDown', bubbles: true }))
    expect(end).toHaveBeenCalledTimes(1)
    const b = mountScroller()
    b.el.dispatchEvent(new KeyboardEvent('keydown', { key: ' ', bubbles: true }))
    expect(b.end).toHaveBeenCalledTimes(1)
  })

  it('starts a new count after a pause, so slow drift never adds up', () => {
    const { el, end } = mountScroller()
    wheel(el, -30)
    vi.setSystemTime(T0 + JUMP_CANCEL_GESTURE_GAP_MS + 1)
    wheel(el, -30)
    expect(end).not.toHaveBeenCalled()
    wheel(el, -30)
    expect(end).toHaveBeenCalledTimes(1)
  })

  it('leaves the jump alone on a tap, which moves nothing', () => {
    const { el, end } = mountScroller()
    el.dispatchEvent(new Event('pointerdown', { bubbles: true }))
    touch(el, 'touchstart', 400)
    touch(el, 'touchend')
    expect(end).not.toHaveBeenCalled()
  })

  it('listens only while a jump waits, and starts each wait from zero', () => {
    const { el, end, view } = mountScroller()
    view.rerender({ active: false })
    wheel(el, -100)
    expect(end).not.toHaveBeenCalled()
    view.rerender({ active: true })
    wheel(el, -30)
    view.rerender({ active: false })
    view.rerender({ active: true })
    wheel(el, -30)
    expect(end).not.toHaveBeenCalled()
  })
})

describe('useReaderScrollBy', () => {
  it('ends a waiting jump once the deltas the pinned card forwards pass the threshold, before applying the one that crosses it', () => {
    const calls: string[] = []
    const scrollBy = vi.fn((dy: number) => { calls.push(`scroll ${dy}`); return dy !== -40 })
    const end = vi.fn(() => { calls.push('end') })
    const { result } = renderHook(() => useReaderScrollBy(true, scrollBy, end))
    expect(result.current(-10)).toBe(true)
    result.current(-10)
    expect(end).not.toHaveBeenCalled()
    // Whether the transcript moved comes back as is, so a card fling stops at an edge.
    expect(result.current(-40)).toBe(false)
    expect(calls).toEqual(['scroll -10', 'scroll -10', 'end', 'scroll -40'])
  })

  it('counts each touch on the card on its own', () => {
    const scrollBy = vi.fn(() => true)
    const end = vi.fn()
    const { result } = renderHook(() => useReaderScrollBy(true, scrollBy, end))
    result.current(-30)
    window.dispatchEvent(new Event('touchstart'))
    result.current(-30)
    expect(end).not.toHaveBeenCalled()
    result.current(-30)
    expect(end).toHaveBeenCalledTimes(1)
  })

  it('keeps one identity when the jump ends, so a swipe over the card keeps its baseline', () => {
    const scrollBy = vi.fn(() => true)
    const end = vi.fn()
    const { result, rerender } = renderHook(({ active }) => useReaderScrollBy(active, scrollBy, end), { initialProps: { active: true } })
    const first = result.current
    first(-60)
    rerender({ active: false })
    expect(result.current).toBe(first)
    first(-60)
    expect(end).toHaveBeenCalledTimes(1)
    expect(scrollBy).toHaveBeenCalledTimes(2)
  })

  it('only scrolls while no jump waits, for a zero delta, or for a nudge', () => {
    const scrollBy = vi.fn(() => true)
    const end = vi.fn()
    const { result, rerender } = renderHook(({ active }) => useReaderScrollBy(active, scrollBy, end), { initialProps: { active: false } })
    result.current(-100)
    rerender({ active: true })
    result.current(0)
    result.current(3)
    result.current(-4)
    expect(end).not.toHaveBeenCalled()
    expect(scrollBy).toHaveBeenCalledTimes(4)
  })
})
