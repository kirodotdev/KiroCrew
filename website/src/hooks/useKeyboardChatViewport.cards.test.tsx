import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, renderHook } from '@testing-library/react'
import { coveredHeight } from '../utils/keyboardCover'
import { useKeyboardChatViewport } from './useKeyboardChatViewport'

vi.mock('./useIsTouchDevice', () => ({ useIsTouchDevice: () => true }))

const FULL = 555, SHORT = 255, BAR = 42, LEAD = 107

/** A phone that lays the page out above its keyboard, with a reply box in the decision cards over the chat. */
describe('shared chat keyboard viewport, under the decision cards', () => {
  let slides: { finish: () => void }[], seen: ResizeObserverCallback[], dvh: number
  let viewport: EventTarget & { width: number; height: number; offsetTop: number; scale: number }
  beforeEach(() => {
    vi.useFakeTimers()
    slides = []
    seen = []
    dvh = FULL + BAR
    localStorage.setItem('mc-keyboard-size', JSON.stringify({ 390: { height: FULL - SHORT, lead: LEAD } }))
    Element.prototype.animate = function () {
      const slide = { playState: 'running', currentTime: 0, startTime: performance.now(), onfinish: null as (() => void) | null, cancel: () => { slide.playState = 'idle' }, finish: () => {
        if (slide.playState !== 'running') return
        slide.playState = 'finished'
        slide.onfinish?.()
      } }
      slides.push(slide)
      return slide as unknown as Animation
    } as unknown as typeof Element.prototype.animate
    viewport = Object.assign(new EventTarget(), { width: 390, height: dvh, offsetTop: 0, scale: 1 })
    vi.stubGlobal('visualViewport', viewport)
    vi.stubGlobal('CSS', { supports: () => true })
    vi.stubGlobal('screen', { orientation: Object.assign(new EventTarget(), { type: 'portrait-primary', angle: 0 }), height: 678, width: 390 })
    vi.stubGlobal('ResizeObserver', class { constructor(callback: ResizeObserverCallback) { seen.push(callback) } observe() {} unobserve() {} disconnect() {} })
  })
  afterEach(() => {
    cleanup()
    document.body.replaceChildren()
    delete (Element.prototype as { animate?: unknown }).animate
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
    localStorage.removeItem('mc-keyboard-size')
    vi.useRealTimers()
  })

  const advance = (ms: number) => act(() => { vi.advanceTimersByTime(ms) })
  const settle = () => { act(() => slides.forEach(s => s.finish())); act(() => vi.advanceTimersToNextFrame()) }
  /** The page is laid out `height` px tall under the bar, and is told of it. */
  const keyboard = (height: number) => {
    dvh = height + BAR
    act(() => seen.forEach(callback => callback([], {} as ResizeObserver)))
    act(() => { viewport.height = dvh; viewport.dispatchEvent(new Event('resize')) })
    act(() => vi.advanceTimersToNextFrame())
  }
  function phone() {
    const [app, outer, inner, list, dock] = Array.from({ length: 5 }, () => document.createElement('div'))
    const [composer, reply] = [0, 1].map(() => document.createElement('textarea')), cards = document.createElement('section')
    app.dataset.testid = 'app-frame'
    list.dataset.keyboardMessages = ''
    dock.dataset.keyboardDock = ''
    composer.dataset.composerInput = ''
    cards.dataset.testid = 'decision-tray-area'
    dock.append(composer)
    inner.append(list, dock)
    outer.append(inner)
    app.append(outer)
    cards.append(reply)
    document.body.append(app, cards)
    const edge = () => (parseFloat(app.style.height) || dvh + parseFloat(app.style.height.split('+')[1] ?? '0')) - BAR
    vi.spyOn(app, 'getBoundingClientRect').mockImplementation(() => DOMRect.fromRect({ height: edge() + BAR }))
    vi.spyOn(outer, 'getBoundingClientRect').mockImplementation(() => DOMRect.fromRect({ y: BAR, height: edge(), width: 390 }))
    vi.spyOn(inner, 'getBoundingClientRect').mockImplementation(() => DOMRect.fromRect({ y: BAR, height: parseFloat(inner.style.height) || edge(), width: 390 }))
    // What the hook measures the page with is as tall as the page.
    const append = document.body.append.bind(document.body)
    const appended = vi.spyOn(document.body, 'append').mockImplementation((...nodes) => {
      vi.spyOn(nodes[0] as HTMLElement, 'getBoundingClientRect').mockImplementation(() => DOMRect.fromRect({ height: dvh }))
      append(...nodes)
    })
    renderHook(() => useKeyboardChatViewport({ current: outer }, { current: inner }))
    appended.mockRestore()
    return { app, inner, list, composer, reply, edge }
  }

  it('keeps the page and the chat where they are while the reply box has a keyboard', () => {
    const view = phone()
    act(() => view.reply.focus())
    keyboard(SHORT)
    advance(5000)
    expect([view.edge(), view.inner.style.height, coveredHeight(view.list)]).toEqual([FULL, '', 0])
    act(() => view.reply.blur())
    advance(100)
    expect(view.edge()).toBe(FULL)
    keyboard(FULL)
    advance(1100)
    expect(view.app.style.height).toBe('')
    expect(vi.getTimerCount()).toBe(0)
  })

  it('lets go of the page when no keyboard comes for the reply box', () => {
    const view = phone()
    act(() => view.reply.focus())
    expect(view.app.style.height).not.toBe('')
    advance(1100)
    expect(view.app.style.height).toBe('')
    expect(vi.getTimerCount()).toBe(0)
  })

  it('keeps the page when typing goes on from the composer to a card', () => {
    const view = phone()
    act(() => view.composer.focus())
    keyboard(SHORT)
    settle()
    act(() => view.reply.focus())
    settle()
    advance(2000)
    expect([view.edge(), view.inner.style.height]).toEqual([FULL, ''])
  })
})
