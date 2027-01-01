import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, renderHook } from '@testing-library/react'
import { useKeyboardChatViewport } from './useKeyboardChatViewport'

vi.mock('./useIsTouchDevice', () => ({ useIsTouchDevice: () => true }))

const REST = 659, BAR = 42, FULL = REST - BAR, CONTENT = 5000

describe('shared chat keyboard viewport, at its edges', () => {
  let slides: { finish: () => void }[]
  let viewport: EventTarget & { width: number; height: number; offsetTop: number; scale: number }
  beforeEach(() => {
    vi.useFakeTimers()
    localStorage.clear()
    slides = []
    Element.prototype.animate = function () {
      const slide = { playState: 'running', currentTime: 0, onfinish: null as (() => void) | null, cancel: () => { slide.playState = 'idle' }, finish: () => {
        if (slide.playState !== 'running') return
        slide.playState = 'finished'
        slide.onfinish?.()
      } }
      slides.push(slide)
      return slide as unknown as Animation
    } as unknown as typeof Element.prototype.animate
    viewport = Object.assign(new EventTarget(), { width: 390, height: REST, offsetTop: 0, scale: 1 })
    vi.stubGlobal('visualViewport', viewport)
    vi.stubGlobal('ResizeObserver', undefined)
  })
  afterEach(() => {
    cleanup()
    document.body.replaceChildren()
    delete (Element.prototype as { animate?: unknown }).animate
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
    vi.useRealTimers()
  })
  /** A pane of one list and one composer. `slack`: what the list says of its own end. `border`: round the slot. */
  function mount({ slack = '', border = 0, top = CONTENT } = {}) {
    const outer = document.createElement('div'), inner = document.createElement('div'), field = document.createElement('textarea')
    const list = document.createElement('div'), dock = document.createElement('div')
    list.dataset.keyboardMessages = slack
    dock.dataset.keyboardDock = ''
    dock.append(field)
    inner.append(list, dock)
    outer.append(inner)
    outer.style.borderBottomWidth = `${border}px`
    document.body.append(outer)
    const room = FULL - 2 * border, tall = () => parseFloat(inner.style.height) || room
    vi.spyOn(outer, 'getBoundingClientRect').mockImplementation(() => DOMRect.fromRect({ y: BAR, height: FULL, width: 390 }))
    vi.spyOn(inner, 'getBoundingClientRect').mockImplementation(() => DOMRect.fromRect({ y: BAR + border, height: tall(), width: 390 }))
    vi.spyOn(list, 'getBoundingClientRect').mockImplementation(() => DOMRect.fromRect({ y: BAR + border, height: tall() }))
    let at = top
    const limit = () => CONTENT - tall()
    Object.defineProperties(list, {
      clientHeight: { get: tall },
      scrollHeight: { get: () => CONTENT },
      scrollTop: { get: () => (at = Math.min(at, limit())), set: (v: number) => { at = Math.min(Math.max(0, v), limit()) } },
    })
    renderHook(() => useKeyboardChatViewport({ current: outer }, { current: inner }))
    act(() => field.focus())
    act(() => vi.advanceTimersToNextFrame())
    return { field, list }
  }
  /** The phone tells of a keyboard of `height` px, and the pane gets there. */
  const keyboard = (height: number) => {
    act(() => { viewport.height = REST - height; viewport.dispatchEvent(new Event('resize')) })
    act(() => vi.advanceTimersToNextFrame())
    act(() => slides.forEach(s => s.finish()))
  }
  const kept = () => JSON.parse(localStorage.getItem('mc-keyboard-size') ?? '{}')[390]?.height

  it.each([
    ['48', 40, true], ['48', 70, false],
    ['', 70, true], ['', 130, false],
  ])('a list whose own end is "%s" px deep, read %i px above it, moves up with the keyboard: %s', (slack, above, moves) => {
    const top = CONTENT - FULL - above, { list } = mount({ slack, top })
    keyboard(265)
    expect(list.scrollTop).toBe(moves ? top + 265 : top)
  })

  it('keeps the size of a keyboard that has come up, and none it goes through on its way out', () => {
    mount()
    keyboard(265)
    expect(kept()).toBe(265)
    for (const height of [180, 130]) {
      keyboard(height)
      expect(kept()).toBe(265)
    }
    // Gone, and another, lower one comes up.
    keyboard(0)
    keyboard(200)
    expect(kept()).toBe(200)
  })

  it('keeps no lower size of the same keyboard because it was measured twice', () => {
    mount()
    keyboard(265)
    keyboard(180)
    // The recheck looks at the same 180 again.
    act(() => vi.advanceTimersByTime(1000))
    keyboard(180)
    expect(kept()).toBe(265)
  })

  // The page's own turn can come later than the view's: a big jump then slides, and does not come to rest in the same frame.
  it.each([390, 500])('keeps the size of the keyboard the other way up after a turn with it up, to a view of %i px', tall => {
    mount()
    keyboard(300)
    // Turned: the wider page is seen for a frame with no keyboard, then with a lower one.
    act(() => { Object.assign(viewport, { width: 844, height: tall }); viewport.dispatchEvent(new Event('resize')) })
    act(() => vi.advanceTimersToNextFrame())
    act(() => { viewport.height = tall - 200; viewport.dispatchEvent(new Event('resize')) })
    act(() => vi.advanceTimersToNextFrame())
    act(() => slides.forEach(s => s.finish()))
    expect(JSON.parse(localStorage.getItem('mc-keyboard-size') ?? '{}')[844]?.height).toBe(200)
  })

  it('looks at a pane with a border no more often than at one without, while no keyboard is up', () => {
    mount({ border: 1 })
    expect(vi.getTimerCount()).toBe(0)
  })
})
