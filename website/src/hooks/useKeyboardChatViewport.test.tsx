import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, renderHook } from '@testing-library/react'
import { afterSlideSettles, slideSettling } from '../utils/panelSlide'
import { coveredHeight } from '../utils/keyboardCover'
import { nextLead, useKeyboardChatViewport } from './useKeyboardChatViewport'
import { evaluateAutoPin } from './virtualizer/FollowController'
import { PAUSE_LEADS_MS } from '../utils/keyboardStart'
import { applyViewportScale, __resetViewportScaleForTests } from '../utils/viewportScale'

const motion = vi.hoisted(() => ({ touch: true, reduced: false, busy: false, animations: [] as SlideStub[] }))
vi.mock('./useIsTouchDevice', () => ({ useIsTouchDevice: () => motion.touch }))
vi.mock('framer-motion', async importOriginal => ({
  ...await importOriginal<typeof import('framer-motion')>(),
  useReducedMotion: () => motion.reduced,
}))

const px = (translate?: string) => parseFloat(translate?.split(' ')[1] ?? '0') || 0

/** A slide of one element, on the page's clock. */
class SlideStub {
  /** Null until the browser draws its first frame, unless the page sets it. */
  startTime: number | null = motion.busy ? null : performance.now()
  playState = 'running'
  onfinish: (() => void) | null = null
  cancel = vi.fn(() => { this.playState = 'idle' })
  constructor(readonly el: HTMLElement, private frames: string[]) {}
  get currentTime() { return this.startTime === null ? 0 : performance.now() - this.startTime }
  offset() {
    const at = Math.max(0, this.currentTime) / (1000 / 60)
    return px(this.frames[Math.min(this.frames.length - 1, Math.round(at))])
  }
  finish() {
    if (this.playState !== 'running') return
    this.playState = 'finished'
    this.onfinish?.()
  }
}
const running = (el: Element | null) => motion.animations.filter(a => a.el === el && a.playState === 'running').at(-1)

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
    motion.busy = false
    motion.animations = []
    LayoutObserver.instances = []
    vi.stubGlobal('ResizeObserver', LayoutObserver)
    orientation = Object.assign(new EventTarget(), { type: 'portrait-primary', angle: 0 })
    vi.stubGlobal('screen', { orientation })
    localStorage.clear()
    Element.prototype.animate = function (this: HTMLElement, frames: { translate: string[] }) {
      const slide = new SlideStub(this, frames.translate)
      motion.animations.push(slide)
      return slide as unknown as Animation
    } as unknown as typeof Element.prototype.animate
    originalViewport = Object.getOwnPropertyDescriptor(window, 'visualViewport')
    viewport = Object.assign(new EventTarget(), { width: 390, height: 659, offsetTop: 0, scale: 1 })
    Object.defineProperty(window, 'visualViewport', { configurable: true, value: viewport })
  })
  afterEach(() => {
    cleanup()
    document.body.replaceChildren()
    delete (Element.prototype as { animate?: unknown }).animate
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
    field.dataset.composerInput = ''
    const list = document.createElement('div')
    const dock = document.createElement('div')
    list.setAttribute('data-keyboard-messages', '')
    dock.setAttribute('data-keyboard-dock', '')
    dock.append(field)
    inner.append(list, dock)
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
    /** Where the composer's bottom edge shows, measured from the pane's top. */
    const exact = () => {
      const slide = running(dock)
      return inner.getBoundingClientRect().height + (slide ? slide.offset() : px(dock.style.translate))
    }
    const height = () => Math.round(exact())
    return { ...view, outer, inner, field, list, dock, height, exact, resize: (h: number, w = width) => {
      naturalHeight = h
      width = w
      act(() => LayoutObserver.instances.forEach(observer => observer.deliver(outer)))
    } }
  }
  function viewportHeight(height: number) {
    act(() => { viewport.height = height; viewport.dispatchEvent(new Event('resize')) })
    frame()
  }
  const finishMotion = () => act(() => [...motion.animations].forEach(a => a.finish()))
  /** Let the slides run for `ms`. */
  const advance = (ms: number) => act(() => vi.advanceTimersByTime(ms))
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
            cycle, portraitGap: 0, landscapeGap: 0, closedLandscape: 308, returningPortrait: 617, restoredPortrait: 617,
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

  it('slides from where it is, with one layout per keyboard move', () => {
    const view = mount()
    for (let cycle = 0; cycle < 2; cycle++) {
      act(() => view.field.focus())
      viewportHeight(394)
      expect(view.height()).toBe(617)
      expect(view.inner.style.height).toBe('617px')
      advance(100)
      const halfway = view.height()
      expect(halfway).toBeGreaterThan(352)
      expect(halfway).toBeLessThan(617)
      // The page catching up with the keyboard changes nothing on screen.
      view.resize(352)
      expect(view.height()).toBe(halfway)
      expect(view.inner.style.height).toBe('617px')
      finishMotion()
      expect(view.inner.style.height).toBe('352px')
      expect(view.height()).toBe(352)
      act(() => view.field.blur())
      viewportHeight(659) // The page still has its keyboard-open height.
      expect(view.height()).toBe(352)
      advance(50)
      const leaving = view.height()
      view.resize(617)
      expect(Math.abs(view.height() - leaving)).toBeLessThan(20)
      finishMotion()
      expect(view.height()).toBe(617)
      expect(view.inner.style.height).toBe('')
    }
  })

  it('slides when the page is laid out for the keyboard before the event', () => {
    const view = mount()
    view.resize(352)
    expect(view.height()).toBe(617)
    advance(50)
    expect(view.height()).toBeLessThan(617)
    expect(view.height()).toBeGreaterThan(352)
    viewportHeight(394)
    finishMotion()
    expect(view.height()).toBe(352)
  })

  it('hides the caret only while its field slides, and leaves the selection alone', () => {
    const view = mount()
    const caret = () => view.field.style.caretColor
    view.field.value = 'one two three'
    view.field.setSelectionRange(5, 5)
    expect(caret()).toBe('')
    viewportHeight(394)
    expect(caret()).toBe('transparent')
    // A taller keyboard, such as another language, turns the slide without showing it.
    advance(100)
    viewportHeight(350)
    expect(caret()).toBe('transparent')
    finishMotion()
    expect(caret()).toBe('')
    expect([view.field.selectionStart, view.field.selectionEnd]).toEqual([5, 5])
    // Closing leaves no focused field. Tapping it again on the way hides the caret at once.
    act(() => view.field.blur())
    viewportHeight(659)
    expect(caret()).toBe('')
    act(() => view.field.focus())
    expect(caret()).toBe('transparent')
    view.unmount()
    expect(caret()).toBe('')
  })

  it('has what reads the rows wait for the end of the slide', () => {
    const view = mount()
    const heights: string[] = []
    viewportHeight(394)
    expect(slideSettling(view.list)).toBe(true)
    afterSlideSettles(view.list, () => heights.push(view.inner.style.height))
    expect(heights).toEqual([])
    finishMotion()
    expect(heights).toEqual(['352px'])
    expect(slideSettling(view.list)).toBe(false)
    // A slide that is dropped lets go of them too.
    viewportHeight(300)
    expect(slideSettling(view.list)).toBe(true)
    view.unmount()
    expect(slideSettling(view.list)).toBe(false)
  })

  it('never hides the caret when the pane does not slide', () => {
    motion.reduced = true
    const view = mount()
    viewportHeight(394)
    expect(view.field.style.caretColor).toBe('')
  })

  it('turns round halfway without a jump', () => {
    const view = mount()
    viewportHeight(394)
    advance(50)
    const before = view.height()
    advance(1000 / 60)
    const turned = view.height()
    const speed = (before - turned) / (1000 / 60)
    const turnedAt = performance.now()
    act(() => view.field.blur())
    viewportHeight(659)
    // It carries on at its speed for a moment, then comes back.
    expect(view.height()).toBeLessThan(turned)
    expect((turned - view.height()) / (performance.now() - turnedAt)).toBeLessThanOrEqual(speed)
    finishMotion()
    expect(view.height()).toBe(617)
  })

  it('leaves the pane to the stylesheet once the keyboard is gone', () => {
    const view = mount()
    viewportHeight(394)
    finishMotion()
    act(() => view.field.blur())
    viewportHeight(659)
    finishMotion()
    expect(view.inner.style.height).toBe('')
    expect(view.dock.style.translate).toBe('')
    expect(view.list.style.translate).toBe('')
    expect(vi.getTimerCount()).toBe(0)
  })

  it('comes back down when the phone closes the keyboard without saying so', () => {
    const view = mount()
    viewportHeight(394)
    finishMotion()
    expect(view.height()).toBe(352)
    // The field keeps focus and no event is sent.
    viewport.height = 659
    act(() => vi.advanceTimersByTime(300))
    finishMotion()
    expect(view.height()).toBe(617)
  })

  it('settles a finished move whose finish was never heard', () => {
    const view = mount()
    viewportHeight(394)
    act(() => view.field.blur())
    frame()
    const slides = motion.animations.filter(a => a.playState === 'running')
    slides.forEach(a => { a.playState = 'finished' })
    expect(view.height()).toBe(617)
    act(() => vi.advanceTimersByTime(300))
    expect(view.inner.style.height).toBe('')
    expect(vi.getTimerCount()).toBe(0)
  })

  /** Give the list a scroll range of `content` px in the pane it sits in. It is never shorter than `least`, and has a title row of `title` px over it. */
  function scrollable(view: ReturnType<typeof mount>, content: number, top: number, least = 0, title = 0) {
    const paneHeight = () => Math.max(least, view.inner.getBoundingClientRect().height - title)
    vi.spyOn(view.list, 'getBoundingClientRect').mockImplementation(() => DOMRect.fromRect({ y: 42 + title, height: paneHeight() }))
    let at = top
    if (least) view.list.style.paddingBottom = `${least}px`
    const limit = () => Math.max(0, content - paneHeight())
    Object.defineProperties(view.list, {
      clientHeight: { get: paneHeight },
      scrollHeight: { get: () => Math.max(content, paneHeight()) },
      scrollTop: { get: () => (at = Math.min(at, limit())), set: (v: number) => { at = Math.min(Math.max(0, v), limit()) } },
    })
    return {
      shownTop: () => view.list.scrollTop - (running(view.list)?.offset() ?? px(view.list.style.translate)),
      grow: (by: number) => { content += by },
    }
  }

  it('keeps the newest message on the composer all the way', () => {
    const view = mount()
    const { shownTop } = scrollable(view, 5000, 5000 - 617)
    const gap = () => 5000 - shownTop() - view.height()
    viewportHeight(394)
    for (let i = 0; i < 12; i++) {
      expect(Math.abs(gap())).toBeLessThan(1)
      advance(1000 / 60)
    }
    finishMotion()
    expect(view.list.scrollTop).toBe(5000 - 352)
    act(() => view.field.blur())
    viewportHeight(659)
    expect(Math.abs(gap())).toBeLessThan(1)
    finishMotion()
    expect(view.list.scrollTop).toBe(5000 - 617)
  })

  it('keeps the row of someone reading further up where it is', () => {
    const view = mount()
    const { shownTop } = scrollable(view, 5000, 2000)
    viewportHeight(394)
    advance(100)
    expect(shownTop()).toBe(2000)
    finishMotion()
    expect(shownTop()).toBe(2000)
    act(() => view.field.blur())
    viewportHeight(659)
    finishMotion()
    expect(shownTop()).toBe(2000)
  })

  it.each([[5000 - 617, 5000 - 352], [2000, 2000]])('keeps a chat at %i in its place as a field outside it brings the keyboard up and away', (top, under) => {
    const view = mount()
    scrollable(view, 5000, top)
    act(() => view.field.blur())
    frame()
    finishMotion()
    expect(view.inner.style.height).toBe('')
    const other = document.body.appendChild(document.createElement('input'))
    act(() => other.focus())
    view.resize(352)
    viewportHeight(394)
    finishMotion()
    expect(view.list.scrollTop).toBe(under)
    act(() => other.blur())
    view.resize(617)
    viewportHeight(659)
    finishMotion()
    expect(view.list.scrollTop).toBe(top)
  })

  it.each([60, 90, 99, 130])('keeps a chat at its end when %i px above it go away', gone => {
    const view = mount()
    scrollable(view, 5000, 5000)
    act(() => view.field.blur())
    frame()
    finishMotion()
    view.resize(617 - gone)
    finishMotion()
    view.resize(617)
    finishMotion()
    expect(view.list.scrollTop).toBe(5000 - 617)
  })

  it.each([20, 50, 90])('leaves a reader %i px above the end where they are as a notice comes over the chat and goes', gap => {
    const view = mount()
    scrollable(view, 5000, 5000)
    viewportHeight(394)
    finishMotion()
    act(() => view.field.blur())
    viewportHeight(659)
    finishMotion()
    view.list.scrollTop = 5000 - 617 - gap
    for (const height of [617 - 90, 617]) {
      view.resize(height)
      finishMotion()
      expect(view.list.scrollTop).toBe(5000 - 617 - gap)
    }
  })

  it.each([[0, 0], [90, 0], [0, 47], [90, 47]])('keeps a chat %i px above its end when a tall composer needs more room than is left, with a title row of %i px', (gap, title) => {
    const view = mount()
    const rest = 5000 - 617 + title - gap
    const { shownTop } = scrollable(view, 5000, rest, 420, title)
    viewportHeight(394)
    finishMotion()
    expect([view.height(), view.list.scrollTop]).toEqual([352, 5000 - 420 - gap])
    act(() => view.field.blur())
    viewportHeight(659)
    expect(Math.abs(shownTop() - (5000 - 420 - gap))).toBeLessThan(1)
    finishMotion()
    expect(view.list.scrollTop).toBe(rest)
  })

  describe('when a turn wraps the messages again before the pane has its new height', () => {
    /** Wider, the messages are shorter, and the browser moves a list past its end back to it. The pane is made shorter only then. */
    function turned(gap: number) {
      const view = mount()
      const { grow } = scrollable(view, 5000, 5000 - 617 - gap)
      view.list.style.overflowAnchor = gap ? 'auto' : 'none'
      const lastWriteTop = view.list.scrollTop
      grow(-2000)
      view.list.scrollTop = 3000 - 617 - gap
      view.resize(308, 844)
      const { clientHeight, scrollHeight, scrollTop } = view.list
      return { scrollTop, ...evaluateAutoPin({ stick: true, geom: { clientHeight, scrollHeight, scrollTop }, lastWriteTop, runActive: false }) }
    }

    it('keeps a chat at its newest message, and following', () => {
      expect(turned(0)).toMatchObject({ scrollTop: 3000 - 308, stick: true })
    })

    it.each([20, 50, 90, 400])('leaves a reader %i px above the end where they are', gap => {
      expect(turned(gap).scrollTop).toBe(3000 - 617 - gap)
    })
  })

  describe('with the end 77 px out of sight, as after a few lines are typed', () => {
    const gap = 77
    /** At rest with the keyboard up. A list that follows its newest message says so in its own style. */
    function typed(follows: boolean) {
      const view = mount()
      const { shownTop } = scrollable(view, 5000, 5000)
      viewportHeight(394)
      finishMotion()
      view.list.scrollTop = 5000 - 352 - gap
      view.list.style.overflowAnchor = follows ? 'none' : 'auto'
      const left = () => 5000 - shownTop() - view.height()
      const close = () => { act(() => view.field.blur()); viewportHeight(659) }
      return { view, left, close }
    }

    it('puts a chat that follows its newest message at it from the first frame', () => {
      const { view, left, close } = typed(true)
      close()
      for (let i = 0; i < 30; i++) {
        expect(Math.abs(left())).toBeLessThan(1)
        advance(1000 / 60)
      }
      finishMotion()
      expect(view.list.scrollTop).toBe(5000 - 617)
    })

    it('is at the newest message too when the keyboard turns round halfway', () => {
      const { view, left, close } = typed(true)
      close()
      advance(80)
      act(() => view.field.focus())
      viewportHeight(394)
      for (let i = 0; i < 20; i++) {
        expect(Math.abs(left())).toBeLessThan(1)
        advance(1000 / 60)
      }
      finishMotion()
      expect(view.list.scrollTop).toBeCloseTo(5000 - 352)
    })

    /** The keyboard comes up over a draft that was there before. */
    function drafted() {
      const view = mount()
      const { shownTop, grow } = scrollable(view, 5000, 5000 - 617 - gap)
      view.list.style.overflowAnchor = 'none'
      viewportHeight(394)
      return { view, shownTop, grow }
    }

    it('is scrolled to its very end all through the slide, with none of its top bare', () => {
      const { view } = drafted()
      for (let i = 0; i < 12; i++) {
        // The phone tells of its true height a moment later.
        if (i === 3) viewportHeight(380)
        expect(view.list.scrollTop).toBe(5000 - view.list.clientHeight)
        // Drawn lower than it is laid out, the list would show nothing over its first row.
        expect(running(view.list)!.offset()).toBeLessThanOrEqual(0)
        advance(1000 / 60)
      }
      finishMotion()
      expect(view.list.scrollTop).toBe(5000 - 338)
    })

    it('goes on following when a message comes in during the slide, with no blank strip over the composer', () => {
      const { view, shownTop, grow } = drafted()
      const lastWriteTop = view.list.scrollTop
      advance(50)
      viewportHeight(380)
      grow(160)
      const { clientHeight, scrollHeight, scrollTop } = view.list
      const { pin, target } = evaluateAutoPin({ stick: true, geom: { clientHeight, scrollHeight, scrollTop }, lastWriteTop, runActive: false })
      expect(pin).toBe(true)
      view.list.scrollTop = target
      for (let i = 0; i < 30; i++) {
        expect(5160 - shownTop() - view.height()).toBeGreaterThan(-1)
        advance(1000 / 60)
      }
      finishMotion()
      expect(view.list.scrollTop).toBe(5160 - 338)
    })

    it('leaves a chat its reader has scrolled up where it is', () => {
      const { view, close } = typed(false)
      close()
      finishMotion()
      expect(view.list.scrollTop).toBe(5000 - 617 - gap)
    })
  })

  it('moves a short chat only by what no longer fits', () => {
    const view = mount()
    const { shownTop } = scrollable(view, 400, 0)
    viewportHeight(394)
    advance(50)
    expect(shownTop()).toBe(0)
    finishMotion()
    expect(shownTop()).toBe(400 - 352)
  })

  describe('on a phone that pans to a focused field', () => {
    beforeEach(() => {
      vi.stubGlobal('CSS', { supports: () => true })
    })
    function tap(field: HTMLElement) {
      const point = { clientX: 10, clientY: 10 }
      const touch = (type: string, lists: object) => act(() => { field.dispatchEvent(Object.assign(new Event(type, { bubbles: true, cancelable: true }), lists)) })
      touch('touchstart', { touches: [point] })
      touch('touchend', { touches: [], changedTouches: [point] })
    }

    it('starts with the keyboard once it has seen one', () => {
      const view = mount(false)
      tap(view.field)
      frame()
      expect(view.height()).toBe(617)
      expect(running(view.dock)).toBeUndefined()
      act(() => vi.advanceTimersByTime(100))
      view.resize(352)
      viewportHeight(394)
      finishMotion()
      act(() => view.field.blur())
      view.resize(617)
      viewportHeight(659)
      finishMotion()
      tap(view.field)
      expect(running(view.dock)).toBeDefined()
      const slides = motion.animations.length
      viewportHeight(394)
      expect(motion.animations).toHaveLength(slides)
      finishMotion()
      expect(view.height()).toBe(352)
    })

    it('stays where it is when the field does not take focus', () => {
      localStorage.setItem('mc-keyboard-size', JSON.stringify({ 390: { height: 265, lead: 107 } }))
      const view = mount(false)
      vi.spyOn(view.field, 'focus').mockImplementation(() => {})
      tap(view.field)
      act(() => vi.advanceTimersByTime(1000))
      expect(motion.animations).toHaveLength(0)
      expect(view.inner.style.height).toBe('')
    })

    it('goes back down and stops guessing when a hardware keyboard is attached', () => {
      localStorage.setItem('mc-keyboard-size', JSON.stringify({ 390: { height: 265, lead: 107 } }))
      const view = mount(false)
      tap(view.field)
      finishMotion()
      expect(view.height()).toBe(352)
      act(() => vi.advanceTimersByTime(1000))
      finishMotion()
      expect(view.height()).toBe(617)
      act(() => view.field.blur())
      frame()
      tap(view.field)
      expect(running(view.dock)).toBeUndefined()
    })
  })

  // In the order an iPhone does it: focus, a late first frame, the page
  // laid out at its final height at once, and the keyboard on its way after that.
  describe('on a phone that lays the page out before the keyboard arrives', () => {
    const FULL = 555, SHORT = 255, BAR = 42
    /** The keyboard moves this long after the tap, and the page is laid out for it this long after that. */
    const LEAD = 107, LAG = 35, SPARE = 8
    let dvh = 0
    beforeEach(() => {
      vi.stubGlobal('CSS', { supports: () => true })
      vi.stubGlobal('screen', { orientation, height: 678, width: 390 })
      viewport.height = dvh = FULL + BAR
      localStorage.setItem('mc-keyboard-size', JSON.stringify({ 390: { height: FULL - SHORT, lead: LEAD } }))
    })
    /** Held at a height of its own, or as tall as the page and some px more. */
    const frameHeight = (app: HTMLElement) => parseFloat(app.style.height) || dvh + parseFloat(app.style.height.split('+')[1] ?? '0')
    function phone() {
      const app = document.createElement('div')
      app.dataset.testid = 'app-frame'
      document.body.append(app)
      const append = document.body.append.bind(document.body)
      const appended = vi.spyOn(document.body, 'append').mockImplementation((...nodes) => {
        const node = nodes[0] as HTMLElement
        if (node.style?.visibility === 'hidden') vi.spyOn(node, 'getBoundingClientRect').mockImplementation(() => DOMRect.fromRect({ height: dvh }))
        append(...nodes)
        if (node.querySelector?.('[data-composer-input]')) app.append(node)
      })
      const view = mount(false)
      appended.mockRestore()
      const appHeight = () => frameHeight(app)
      vi.spyOn(app, 'getBoundingClientRect').mockImplementation(() => DOMRect.fromRect({ height: appHeight() }))
      vi.spyOn(view.outer, 'getBoundingClientRect').mockImplementation(() => DOMRect.fromRect({ y: BAR, height: appHeight() - BAR, width: 390 }))
      vi.spyOn(view.inner, 'getBoundingClientRect').mockImplementation(() => DOMRect.fromRect({ y: BAR, height: parseFloat(view.inner.style.height) || appHeight() - BAR, width: 390 }))
      const relay = (height: number) => {
        dvh = height + BAR
        act(() => LayoutObserver.instances.forEach(o => o.targets.forEach(t => o.deliver(t))))
      }
      const tap = () => {
        const point = { clientX: 10, clientY: 10 }
        for (const [type, lists] of [['touchstart', { touches: [point] }], ['touchend', { touches: [], changedTouches: [point] }]] as const) {
          act(() => { view.field.dispatchEvent(Object.assign(new Event(type, { bubbles: true, cancelable: true }), lists)) })
        }
      }
      /** Where the app frame cuts the page off, measured from the pane's top. */
      return { ...view, app, relay, tap, edge: () => appHeight() - BAR }
    }

    /** Where the keyboard's top edge is *ms* after it set off, from below the page to the end of the short pane. */
    const keyboard = (ms: number) => SHORT + (FULL + 64 - SHORT) * (1 + 0.0235 * Math.max(0, ms)) * Math.exp(-0.0235 * Math.max(0, ms))
    const lead = () => (JSON.parse(localStorage.getItem('mc-keyboard-size')!) as Record<string, { lead: number } | undefined>)[390]?.lead

    it.each([[80, 94], [95, 101], [LEAD, LEAD], [118, 113]])('goes by the last keyboard when no frame tells of this one, and over to its own curve once the page is laid out, when it sets off %i ms after the tap', (after, kept) => {
      const view = phone()
      view.tap()
      advance(after)
      expect(view.height()).toBe(FULL)
      advance(LAG)
      view.relay(SHORT)
      for (let ms = LAG; ms < 400; ms += 20) {
        const own = Math.min(FULL, keyboard(ms)), last = Math.min(FULL, keyboard(ms + after - LEAD - SPARE))
        // The rounding of a stub that shows whole frames only, in both ways.
        expect(view.height()).toBeGreaterThan(Math.min(own, last) - 32)
        expect(view.height()).toBeLessThan(Math.max(own, last) + 32)
        if (ms > LAG + 140) expect(Math.abs(view.height() - own)).toBeLessThan(26)
        advance(20)
      }
      finishMotion()
      expect(view.height()).toBe(SHORT)
      viewportHeight(SHORT + BAR)
      expect(lead()).toBe(kept)
    })

    it.each([['no', undefined], ['no lead in the', 0], ['an absurd', 900], ['a broken', 'x']])('goes up from the tap on with %s record too, on the time a keyboard is known to take', (_, was) => {
      if (was === undefined) localStorage.clear()
      else localStorage.setItem('mc-keyboard-size', JSON.stringify({ 390: { height: FULL - SHORT, lead: was } }))
      const view = phone()
      view.tap()
      expect(motion.animations.filter(a => a.el === view.dock)).toHaveLength(1)
      advance(LEAD + LAG)
      expect(view.height()).toBeLessThan(FULL - 20)
      view.relay(SHORT)
      for (let ms = LAG; ms < 400; ms += 1000 / 60) {
        const at = view.exact()
        advance(1000 / 60)
        expect(at - view.exact()).toBeLessThan(85)
      }
      expect(view.height()).toBe(SHORT)
      viewportHeight(SHORT + BAR)
      finishMotion()
      expect(view.height()).toBe(SHORT)
      expect(lead()).toBe(LEAD)
    })

    it('keeps the time of each width apart, and none that no keyboard takes', () => {
      localStorage.setItem('mc-keyboard-size', JSON.stringify({ 844: { height: 180, lead: 60 } }))
      const view = phone()
      view.tap()
      advance(600)
      view.relay(SHORT)
      viewportHeight(SHORT + BAR)
      finishMotion()
      expect(JSON.parse(localStorage.getItem('mc-keyboard-size')!)).toEqual({ 844: { height: 180, lead: 60 }, 390: { height: FULL - SHORT, lead: 0 } })
    })

    /** The phone's screen, which draws a frame only when told to. */
    function screen(view: ReturnType<typeof mount>) {
      let waiting: [number, FrameRequestCallback][] = [], id = 0
      vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { waiting.push([++id, cb]); return id })
      vi.stubGlobal('cancelAnimationFrame', (one: number) => { waiting = waiting.filter(([other]) => other !== one) })
      // A page that is not drawn runs no timer either, and its clock goes on.
      let was = view.exact(), lost = 0
      const now = performance.now.bind(performance)
      vi.spyOn(performance, 'now').mockImplementation(() => now() + lost)
      /** The next frame, *ms* after the last one: how far the composer went in it. */
      return (ms = 1000 / 60) => {
        lost += ms - 1000 / 60
        advance(1000 / 60)
        const due = waiting
        waiting = []
        act(() => due.forEach(([, cb]) => cb(performance.now())))
        const at = view.exact(), step = at - was
        was = at
        return step
      }
    }

    it.each([[80, undefined, 80], [80, 120, 100], [0, 120, 120], [80, 0, 80]])('keeps for the next tap, of %i ms after %s ms, %i ms', (now, last, kept) => {
      expect(nextLead(now, last)).toBe(kept)
    })

    it('goes down in small steps when closed on its way up, behind a picture that stands still', () => {
      const view = phone(), draw = screen(view)
      view.tap()
      for (let i = 0; i < 10; i++) draw()
      view.relay(SHORT)
      for (let i = 0; i < 4; i++) draw()
      const at = view.exact()
      expect(at).toBeGreaterThan(SHORT + 5)
      act(() => view.field.blur())
      // The page runs on, but none of these frames is shown.
      for (let i = 0; i < 4; i++) draw()
      expect(view.exact()).toBeLessThan(at + 5)
      view.relay(FULL)
      const steps = Array.from({ length: 20 }, () => draw())
      // The first is that of one frame more.
      steps.forEach(step => { expect(step).toBeGreaterThanOrEqual(-0.01); expect(step).toBeLessThan(135) })
      expect(view.height()).toBe(FULL)
    })

    it('leaves a slide that was timed right alone, and has it wait for the keyboard by itself', () => {
      const view = phone()
      view.tap()
      advance(LEAD + SPARE)
      // It runs before the keyboard does: the page need not wake it.
      const slides = motion.animations.filter(a => a.el === view.dock), last = slides.at(-1)!
      expect(last.currentTime).toBeGreaterThanOrEqual(0)
      advance(LAG - SPARE)
      view.relay(SHORT)
      viewportHeight(SHORT + BAR)
      advance(300)
      expect(motion.animations.filter(a => a.el === view.dock)).toHaveLength(slides.length)
      expect(last.cancel).not.toHaveBeenCalled()
    })

    it.each([60, 90, 140, 200])('sets off with a keyboard told of by the first frame after a pause of %i ms, whatever the last one took', pause => {
      const view = phone(), draw = screen(view)
      view.tap()
      draw()
      draw(pause)
      const starts = performance.now() + PAUSE_LEADS_MS, slides = () => motion.animations.filter(a => a.el === view.dock)
      const told = slides().length
      for (let i = 0; i < 24; i++) {
        if (i === 4) { view.relay(SHORT); viewportHeight(SHORT + BAR) }
        draw()
        const top = Math.min(FULL, keyboard(performance.now() - starts))
        // A slide shows whole frames here.
        expect(Math.abs(view.exact() - top)).toBeLessThan(54)
      }
      expect(view.exact()).toBe(SHORT)
      // The page's layout agreed with it.
      expect(slides()).toHaveLength(told)
      finishMotion()
      expect(lead()).toBe(nextLead(Math.round(1000 / 60 + pause + PAUSE_LEADS_MS), LEAD))
    })

    it.each([['tapped', true], ['given focus', false]])('keeps the page at full height when it was turned before the composer was first %s', (_, tapped) => {
      localStorage.setItem('mc-keyboard-size', JSON.stringify({ 844: { height: 180, lead: LEAD } }))
      const view = phone()
      // The other way up, and nothing was in use yet. No keyboard is up.
      viewport.width = 844
      dvh = 390
      viewportHeight(390)
      if (tapped) view.tap()
      else act(() => view.field.focus())
      expect(view.app.style.height).toBe('390px')
      // A tap tells of the keyboard to come, so the composer goes at once.
      expect(!!running(view.dock)).toBe(tapped)
    })

    it('counts on no second keyboard when a field elsewhere has one up already', () => {
      const view = phone(), other = document.createElement('input')
      document.body.append(other)
      act(() => other.focus())
      localStorage.setItem('mc-keyboard-size', JSON.stringify({ 844: { height: 180, lead: LEAD } }))
      viewport.width = 844
      dvh = 210
      viewportHeight(210)
      view.tap()
      expect(running(view.dock)).toBeUndefined()
    })

    it.each([['up', SHORT + BAR, false], ['down', FULL + BAR, true]])('goes by the page for a field in a frame of its own with the keyboard %s', (_, height, slides) => {
      const view = phone(), page = document.createElement('iframe')
      act(() => view.field.focus())
      act(() => view.field.blur())
      finishMotion()
      document.body.append(page)
      act(() => page.focus())
      advance(1500)
      dvh = height
      viewportHeight(height)
      finishMotion()
      view.tap()
      expect(!!running(view.dock)).toBe(slides)
    })

    it('goes by a page made shorter with no keyboard, and not by one a keyboard is still leaving', () => {
      const rest = () => document.documentElement.style.getPropertyValue('--rest-vh')
      const view = phone(), shorter = (height: number) => { dvh = height; viewportHeight(height) }
      advance(1500)
      act(() => view.field.focus())
      act(() => view.field.blur())
      shorter(SHORT + BAR)
      expect(rest()).toBe('5.970px')
      shorter(FULL + BAR)
      advance(1500)
      shorter(500)
      expect(rest()).toBe('5.000px')
      const page = document.createElement('iframe')
      document.body.append(page)
      act(() => page.focus())
      expect(document.activeElement).toBe(page)
      advance(1500)
      shorter(SHORT + BAR)
      expect(rest()).toBe('5.000px')
    })

    it('keeps the page at full height for one pane when another lets go of it', () => {
      const first = phone(), app = first.app
      const outer = document.createElement('div'), inner = document.createElement('div'), field = document.createElement('textarea')
      field.dataset.composerInput = ''
      inner.append(field)
      outer.append(inner)
      app.append(outer)
      const second = renderHook(() => useKeyboardChatViewport({ current: outer }, { current: inner }))
      act(() => first.field.focus())
      act(() => field.focus())
      expect(app.style.height).toBe(`${FULL + BAR}px`)
      first.unmount()
      expect(app.style.height).toBe(`${FULL + BAR}px`)
      second.unmount()
      expect(app.style.height).toBe('')
    })

    it('tells the page how tall its view is with no keyboard over it, for what is sized by that', () => {
      const rest = () => document.documentElement.style.getPropertyValue('--rest-vh')
      const view = phone(), was = rest()
      expect(parseFloat(was)).toBeGreaterThan(0)
      view.tap()
      advance(LEAD + LAG)
      view.relay(SHORT)
      viewportHeight(SHORT + BAR)
      expect(rest()).toBe(was)
      finishMotion()
      expect(rest()).toBe(was)
    })

    describe('once the page is turned', () => {
      const rest = () => document.documentElement.style.getPropertyValue('--rest-vh')
      let across = 390
      const turn = () => { dvh = 390; across = 844; act(() => { window.dispatchEvent(new Event('resize')) }) }
      beforeEach(() => {
        across = 390
        vi.spyOn(document.documentElement, 'clientWidth', 'get').mockImplementation(() => across)
      })

      it.each([['the visual viewport', true], ['the page', false]])('goes by the new height, with %s turned first', (_, viewportFirst) => {
        phone()
        expect(rest()).toBe('5.970px')
        if (!viewportFirst) turn()
        viewport.width = 844
        viewportHeight(390)
        if (viewportFirst) { turn(); frame() }
        expect(rest()).toBe('3.900px')
      })

      it('keeps no height of the other way up while a field is in use', () => {
        const view = phone()
        act(() => view.field.focus())
        turn()
        frame()
        expect(rest()).toBe('')
        act(() => view.field.blur())
        frame()
        expect(rest()).toBe('3.900px')
      })

      it('keeps none after the chat was left either', () => {
        phone().unmount()
        expect(rest()).toBe('5.970px')
        turn()
        expect(rest()).toBe('')
      })
    })

    it.each([[1, 237], [1.5, 158]])('takes the first keyboard to be a share of the screen at a page scale of %f too', (scale, tall) => {
      localStorage.clear()
      viewport.scale = scale
      const meta = document.createElement('meta')
      meta.name = 'viewport'
      document.head.append(meta)
      applyViewportScale(scale * 100)
      const view = phone()
      view.tap()
      finishMotion()
      expect(FULL - view.height()).toBe(tall)
      meta.remove()
    })

    it.each([[250, false], [250, true], [450, true]])('comes up step by step after the page was busy for %i ms from the tap on, told before its first frame: %s', (busy, before) => {
      const view = phone(), draw = screen(view)
      view.tap()
      if (before) { advance(busy); view.relay(SHORT) }
      const steps = [draw(before ? undefined : busy)]
      if (!before) view.relay(SHORT)
      for (let i = 0; i < 30; i++) steps.push(draw())
      // A slide shows whole frames here.
      expect(Math.min(...steps)).toBeGreaterThan(-85)
      expect(steps.filter(d => d < -1).length).toBeGreaterThan(6)
      expect(view.height()).toBe(SHORT)
      viewportHeight(SHORT + BAR)
      // How long the keyboard took is not known, so it is not kept.
      expect(lead()).toBe(LEAD)
    })

    describe('as the keyboard goes away', () => {
      /** How the keyboard comes back down, *ms* after it set off: the way it came. */
      const leaving = (ms: number) => SHORT + FULL + 64 - keyboard(ms)
      const BACK = 60
      function open() {
        const view = phone()
        view.tap()
        advance(LEAD + LAG)
        view.relay(SHORT)
        viewportHeight(SHORT + BAR)
        finishMotion()
        advance(1000)
        return view
      }
      /** The composer stays above the keyboard, which set off at *starts*, and is at the page's end as soon as it. */
      const follows = (view: ReturnType<typeof open>, starts: number) => {
        for (let ms = performance.now() - starts; ms < 400; ms = performance.now() - starts) {
          expect(view.height()).toBeLessThanOrEqual(Math.min(FULL, leaving(ms)) + 1)
          if (ms > 320) expect(view.height()).toBe(FULL)
          advance(20)
        }
        finishMotion()
        expect([view.height(), view.inner.style.height, view.app.style.height]).toEqual([FULL, '', ''])
      }

      it.each([
        ['its Done key', false, 0, 'portrait-primary'],
        ['its Done key, on an upright screen told as a wide one', false, 0, 'landscape-primary'],
        ['a touch in the page', true, 32, 'portrait-primary'],
      ])('leaves with it when that was put away by %s', (_, touch, after, screenType) => {
        orientation.type = screenType
        const view = open()
        if (touch) act(() => { window.dispatchEvent(new Event('touchend')) })
        const starts = performance.now() + after
        act(() => view.field.blur())
        frame()
        advance(after + BACK - 16)
        view.relay(FULL)
        follows(view, starts)
      })

      it('is never below a keyboard that sets off long after the field was left', () => {
        const view = open(), draw = screen(view), late = 100
        act(() => view.field.blur())
        let told: number | undefined, met = 0
        for (let i = 1; i < 40; i++) {
          draw()
          const ms = i * 1000 / 60 - late
          if (told === undefined && ms >= BACK - 8) { told = view.exact(); view.relay(FULL); continue }
          if (told === undefined) continue
          // It waits where it was when the page told of it, for the keyboard to come past.
          expect(view.exact()).toBeLessThanOrEqual(Math.max(told, leaving(ms)) + 1)
          if (view.exact() > told + 1 && leaving(ms) - view.exact() < 40) met++
        }
        expect(told).toBeGreaterThan(leaving(BACK))
        expect(met).toBeGreaterThan(1)
        expect(view.exact()).toBe(FULL)
      })

      /** The most the keyboard itself goes in one 60 Hz frame. */
      const FASTEST = 53
      /** It goes after the keyboard in ever shorter steps, the first one the longest, and is there within *most* frames. Where it catches up it goes on with the keyboard. */
      const chases = (steps: number[], most = 13, first = 192) => {
        const moves = steps.filter(d => Math.abs(d) > 0.5)
        expect(Math.min(...steps)).toBeGreaterThanOrEqual(0)
        expect(moves.length).toBeLessThanOrEqual(most)
        expect(moves[0]).toBeLessThan(first)
        moves.slice(1).forEach((d, i) => expect(d).toBeLessThan(moves[i]))
        expect(moves.at(-1)).toBeLessThan(10)
      }

      it.each([[2, 0], [5, 0], [7, 0], [5, 42]])('sets off from where it stands after %i frames the phone did not draw, left %i ms late, and goes after the keyboard in ever shorter steps', (lost, late) => {
        const view = open(), draw = screen(view)
        advance(late)
        act(() => view.field.blur())
        const steps = [draw(lost * 1000 / 60 - late + 6)]
        view.relay(FULL)
        for (let i = 0; i < 16; i++) steps.push(draw())
        chases(steps)
        expect(view.exact()).toBe(FULL)
      })

      it.each([3, 4, 5])('stays until the page has its height back, %i frames after the keyboard set off, as nothing it draws is seen before', back => {
        const view = open(), draw = screen(view)
        act(() => view.field.blur())
        const before = Array.from({ length: back }, () => draw())
        expect(before.every(d => d === 0)).toBe(true)
        view.relay(FULL)
        const steps = Array.from({ length: 12 }, (_, i) => {
          const step = draw()
          // Never lower than the keyboard's top edge.
          expect(view.exact()).toBeLessThanOrEqual(Math.min(FULL, leaving((back + 1 + i) * 1000 / 60)) + 0.3)
          return step
        })
        expect(steps[0]).toBeGreaterThan(60)
        chases(steps)
        expect(view.exact()).toBe(FULL)
      })

      it('takes ever shorter steps where a frame comes late and the next one close behind it, as they do when the page has just been laid out', () => {
        const view = open(), draw = screen(view)
        act(() => view.field.blur())
        for (let i = 0; i < 4; i++) draw()
        view.relay(FULL)
        chases([draw(27), draw(6), ...Array.from({ length: 10 }, () => draw())])
        expect(view.exact()).toBe(FULL)
      })

      it('goes after it as fast when the field is left only once the page has its height back', () => {
        const view = open(), draw = screen(view)
        for (let i = 0; i < 4; i++) draw()
        view.relay(FULL)
        draw()
        act(() => view.field.blur())
        const steps = Array.from({ length: 16 }, () => draw())
        chases(steps)
        expect(view.exact()).toBe(FULL)
      })

      it('goes by itself when the page is told late', () => {
        const view = open(), draw = screen(view)
        act(() => view.field.blur())
        const steps = Array.from({ length: 22 }, (_, i) => {
          if (i === 9) view.relay(FULL)
          return draw()
        })
        expect(steps.slice(0, 5).every(d => d === 0)).toBe(true)
        expect(Math.min(...steps)).toBe(0)
        expect(Math.max(...steps)).toBeLessThan(112)
        expect(view.exact()).toBe(FULL)
      })

      it('is no later on a phone that draws half as many frames', () => {
        const view = open(), draw = screen(view), steps: number[] = []
        act(() => view.field.blur())
        for (let i = 1; i < 10; i++) {
          steps.push(draw(1000 / 30))
          if (i === 2) view.relay(FULL)
        }
        chases(steps, 9, 245)
        expect(view.exact()).toBe(FULL)
      })

      it('goes up again from where it is while it still makes up for frames not drawn', () => {
        const view = open(), draw = screen(view)
        act(() => view.field.blur())
        draw(75)
        view.relay(FULL)
        draw()
        draw()
        view.tap()
        const steps = [draw()]
        view.relay(SHORT)
        for (let i = 0; i < 40; i++) {
          steps.push(draw())
          expect(view.exact()).toBeLessThan(FULL)
        }
        // A slide up shows the nearest of its 60 Hz frames here.
        expect(Math.max(...steps.map(Math.abs))).toBeLessThan(FASTEST + 12)
        expect(view.height()).toBe(SHORT)
      })

      it.each([4, 6, 8, 9])('stays where it was last seen when tapped again %i frames into its way down, and goes back up with the keyboard', frames => {
        const view = open(), draw = screen(view)
        act(() => view.field.blur())
        for (let i = 1; i <= frames; i++) {
          draw()
          if (i === 4) view.relay(FULL)
        }
        const at = view.exact()
        // The phone shows none of the page's frames until the keyboard has turned round.
        view.tap()
        for (let ms = 0; ms < LEAD + LAG; ms += 1000 / 60) expect([draw(), view.exact()]).toEqual([0, at])
        view.relay(SHORT)
        expect(Math.abs(view.exact() - at)).toBeLessThan(8)
        for (let ms = LAG; ms < 500; ms += 1000 / 60) {
          // Up only, never past its place, and never behind the keyboard. A slide shows whole frames here.
          expect(Math.abs(draw())).toBeLessThan(FASTEST + 6)
          expect(view.exact()).toBeGreaterThanOrEqual(SHORT)
          expect(view.exact()).toBeLessThanOrEqual(Math.min(at, keyboard(ms)) + 6)
        }
        finishMotion()
        expect(view.exact()).toBe(SHORT)
      })

      it('goes on down when it is tapped again and no keyboard comes', () => {
        const view = open(), draw = screen(view)
        act(() => view.field.blur())
        for (let i = 1; i <= 5; i++) {
          draw()
          if (i === 4) view.relay(FULL)
        }
        const at = view.exact()
        view.tap()
        const steps = Array.from({ length: 32 }, () => draw())
        expect(at).toBeLessThan(FULL - 100)
        expect(Math.max(...steps)).toBeLessThan(FASTEST)
        expect(Math.min(...steps)).toBe(0)
        expect(view.exact()).toBe(FULL)
      })

      it('turns round halfway up without a jump', () => {
        const view = phone()
        view.tap()
        advance(LEAD + LAG)
        view.relay(SHORT)
        advance(60)
        const at = view.height()
        expect(at).toBeGreaterThan(SHORT + 60)
        expect(at).toBeLessThan(FULL - 60)
        act(() => view.field.blur())
        frame()
        expect(Math.abs(view.height() - at)).toBeLessThan(50)
        view.relay(FULL)
        advance(500)
        expect(view.height()).toBe(FULL)
      })
    })

    it('comes from as far down as the keyboard does when the phone tells its upright screen as a wide one', () => {
      orientation.type = 'landscape-primary'
      const view = phone()
      view.tap()
      advance(LEAD + LAG)
      view.relay(SHORT)
      for (let ms = LAG; ms < 200; ms += 20) {
        expect(Math.abs(view.height() - Math.min(FULL, keyboard(ms - SPARE)))).toBeLessThan(26)
        advance(20)
      }
    })

    it('never cuts the composer or the messages off while the keyboard is on its way', () => {
      const view = phone()
      view.tap()
      advance(1000 / 60)
      view.relay(SHORT)
      for (let i = 0; i < 12; i++) {
        expect(view.edge()).toBe(FULL)
        expect(view.height()).toBeLessThanOrEqual(view.edge())
        advance(1000 / 60)
      }
      viewportHeight(SHORT + BAR)
      expect(view.edge()).toBe(FULL)
      finishMotion()
      // The pane ends above the keyboard. The frame and the messages stay behind it.
      expect([view.edge(), view.inner.style.height, view.height(), coveredHeight(view.list)]).toEqual([FULL, `${SHORT}px`, SHORT, FULL - SHORT])
      advance(5000)
      expect([view.edge(), coveredHeight(view.list)]).toEqual([FULL, FULL - SHORT])
    })

    it('keeps the page behind the keyboard while the keyboard changes its height', () => {
      const view = phone()
      const open = (height: number) => { view.relay(height); viewportHeight(height + BAR); finishMotion() }
      view.tap()
      open(SHORT)
      // A row of suggestions, then another language, then back.
      for (const height of [SHORT - 40, SHORT - 140, SHORT]) {
        view.relay(height)
        expect(view.edge()).toBe(FULL)
        open(height)
        expect([view.edge(), view.height(), coveredHeight(view.list)]).toEqual([FULL, height, FULL - height])
      }
    })

    describe('with the messages and the composer in one box', () => {
      /** Its parts in the box the pages put them in, the messages *up* px from their end. */
      function boxed(up: number) {
        const view = phone(), box = document.createElement('div'), clip = document.createElement('div')
        box.dataset.keyboardSlide = ''
        box.append(view.list, view.dock)
        clip.append(box)
        view.inner.append(clip)
        const tall = () => parseFloat(view.inner.style.height) || FULL
        Object.defineProperties(view.list, {
          clientHeight: { get: () => tall() + coveredHeight(view.list) },
          scrollHeight: { get: () => 2000 + coveredHeight(view.list) },
        })
        view.list.scrollTop = 2000 - FULL - up
        return { ...view, box, clip }
      }
      /** The message box of an opening chat, drawn over the pane. */
      const covered = (view: { inner: HTMLElement }) => {
        const cover = document.createElement('div')
        cover.dataset.keyboardCover = ''
        return view.inner.appendChild(cover)
      }
      const offset = (el: HTMLElement) => motion.animations.find(a => a.el === el)!.offset()
      const moved = () => [...new Set(motion.animations.map(a => a.el))]

      it('moves that one box up and down, so neither can be seen a frame behind the other', () => {
        const view = boxed(0), draw = screen(view), cover = covered(view)
        view.tap()
        expect(moved()).toEqual([view.box, cover])
        expect(view.clip.style.overflow).toBe('clip')
        advance(LEAD + LAG)
        view.relay(SHORT)
        viewportHeight(SHORT + BAR)
        finishMotion()
        act(() => view.field.blur())
        view.relay(FULL)
        for (let i = 0; i < 3; i++) draw()
        expect(px(view.box.style.translate)).toBeLessThan(-20)
        expect([view.list.style.translate, view.dock.style.translate]).toEqual(['', ''])
        expect(cover.style.translate).toBe(view.box.style.translate)
        for (let i = 0; i < 20; i++) draw()
        expect([view.box.style.translate, view.box.style.willChange, view.clip.style.overflow, cover.style.translate]).toEqual(['', '', '', ''])
      })

      it('moves the composer alone while the messages are scrolled up, and those stay where they are read', () => {
        const view = boxed(900), cover = covered(view)
        view.tap()
        expect(moved()).toEqual([view.dock, cover, view.list])
        const list = motion.animations.find(a => a.el === view.list)!
        expect(list.offset()).toBe(0)
        advance(LEAD + 150)
        expect(list.offset()).toBe(0)
        expect(offset(view.dock)).toBeLessThan(-100)
        expect(offset(cover)).toBe(offset(view.dock))
      })
    })

    describe('the first time on a phone', () => {
      const first = (screen: object, was?: string) => {
        vi.stubGlobal('screen', { orientation, ...screen })
        localStorage.clear()
        if (was) localStorage.setItem('mc-keyboard-size', was)
        const view = phone()
        view.tap()
        return view
      }

      it('goes up from the tap on too, and all the way once the page is laid out', () => {
        const view = first({ width: 390, height: 744 })
        expect(motion.animations.some(a => a.el === view.dock)).toBe(true)
        advance(LEAD + LAG)
        const at = view.height()
        expect(at).toBeLessThan(FULL)
        view.relay(SHORT)
        // It goes on from there, never back. A slide shows whole frames here.
        expect(view.height()).toBeLessThanOrEqual(at + 20)
        for (let ms = 0; ms < 500; ms += 1000 / 60) {
          const before = view.exact()
          advance(1000 / 60)
          expect(view.exact()).toBeLessThanOrEqual(before + 0.01)
          expect(before - view.exact()).toBeLessThan(85)
        }
        expect(view.height()).toBe(SHORT)
        viewportHeight(SHORT + BAR)
        finishMotion()
        expect(lead()).toBe(LEAD)
      })

      it('goes back to rest when no keyboard comes, and does not guess again', () => {
        const view = first({ width: 390, height: 744 })
        advance(2500)
        finishMotion()
        expect(view.height()).toBe(FULL)
        expect(JSON.parse(localStorage.getItem('mc-keyboard-size')!)).toEqual({ 390: null })
        motion.animations.length = 0
        act(() => view.field.blur())
        advance(1000)
        view.tap()
        expect(motion.animations).toHaveLength(0)
      })

      it('does not guess on a tablet', () => {
        first({ width: 820, height: 1180 })
        expect(motion.animations).toHaveLength(0)
      })
    })

    describe('with its last line at the end of what is seen', () => {
      /** The page ends `margin` px above the view's end, and the dock has a shelf `row` px tall with 4px under it. */
      function shelved(margin: number, row: number) {
        const view = phone(), shelf = document.createElement('div')
        shelf.className = 'glass-shelf'
        view.dock.append(shelf)
        const tall = (el: HTMLElement) => parseFloat(el.style.height)
        vi.spyOn(view.dock, 'getBoundingClientRect').mockImplementation(() => DOMRect.fromRect({ y: 400, height: 100 }))
        vi.spyOn(shelf, 'getBoundingClientRect').mockImplementation(() => DOMRect.fromRect({ y: 496 - row, height: row }))
        const room = () => frameHeight(view.app) - BAR - margin
        vi.spyOn(view.outer, 'getBoundingClientRect').mockImplementation(() => DOMRect.fromRect({ y: BAR, height: room(), width: viewport.width }))
        vi.spyOn(view.inner, 'getBoundingClientRect').mockImplementation(() => DOMRect.fromRect({ y: BAR, height: tall(view.inner) || room(), width: viewport.width }))
        return view
      }

      it.each([['a shelf of text', 0, 32, 10], ['an empty shelf and a page margin', 8, 4, 8], ['a page that ends far up', 90, 32, 10 - 90]])('goes there in one way and back to rest: %s', (_, margin, row, lower) => {
        const view = shelved(margin, row), draw = screen(view), seen: number[] = []
        const look = (frames: number) => { for (let i = 0; i < frames; i++) { draw(); seen.push(view.exact()) } }
        view.tap()
        look(6)
        view.relay(SHORT)
        look(4)
        viewportHeight(SHORT + BAR)
        look(30)
        finishMotion()
        expect(view.height()).toBe(SHORT + lower)
        if (margin <= 16) for (let i = 1; i < seen.length; i++) expect(seen[i]).toBeLessThanOrEqual(seen[i - 1] + 0.01)
        act(() => view.field.blur())
        view.relay(FULL)
        look(60)
        viewportHeight(FULL + BAR)
        expect([view.height(), view.inner.style.height]).toEqual([FULL - margin, ''])
      })

      describe('turned with the keyboard up', () => {
        /** Turn to *width*. The keyboard can go away for a moment on the way. */
        const turn = (view: ReturnType<typeof shelved>, width: number, height: number, rest?: number) => {
          viewport.width = width
          for (const tall of rest ? [rest, height] : [height]) {
            view.relay(tall)
            viewportHeight(tall + BAR)
            finishMotion()
            advance(600)
          }
        }
        const up = (margin: number, row: number) => {
          const view = shelved(margin, row)
          view.tap()
          view.relay(SHORT)
          viewportHeight(SHORT + BAR)
          finishMotion()
          return view
        }

        it.each([['a shelf of text', 0, 32, 10], ['an empty shelf and a page margin', 8, 4, 8]])('stands there after every turn: %s', (_, margin, row, lower) => {
          const view = up(margin, row)
          expect(view.height()).toBe(SHORT + lower)
          for (const rests of [[undefined, undefined], [270, FULL]]) for (let i = 0; i < 3; i++) {
            turn(view, 678, 88, rests[0])
            expect(view.height()).toBe(88 + lower)
            expect(view.edge()).toBeGreaterThanOrEqual(view.height())
            turn(view, 390, SHORT, rests[1])
            expect(view.height()).toBe(SHORT + lower)
            // The frame reaches as far down, so it cuts nothing off.
            expect(view.edge()).toBeGreaterThanOrEqual(view.height())
          }
        })

        it('stays put as the field is left, until the page has its height back', () => {
          const view = up(8, 4)
          turn(view, 678, 88)
          turn(view, 390, SHORT)
          act(() => view.field.blur())
          advance(100)
          expect(view.height()).toBe(SHORT + 8)
          view.relay(FULL)
          viewportHeight(FULL + BAR)
          advance(1500)
          finishMotion()
          expect([view.height(), view.inner.style.height, view.app.style.height]).toEqual([FULL - 8, '', ''])
        })

        it.each([[1, 'left'], [2, 'left'], [1, 'elsewhere'], [2, 'elsewhere'], [1, 'tapped'], [2, 'tapped']])('does not move as the field is used again after %i turns: %s', (turns, how) => {
          const view = up(8, 4), other = document.body.appendChild(document.createElement('input'))
          for (let i = 0; i < turns; i++) turn(view, i % 2 ? 390 : 678, i % 2 ? SHORT : 88)
          const stands = view.height()
          act(() => how === 'elsewhere' ? other.focus() : view.field.blur())
          advance(60)
          if (how === 'tapped') view.tap()
          else act(() => view.field.focus())
          for (let i = 0; i < 12; i++) {
            advance(100)
            expect(view.height()).toBe(stands)
            expect(view.edge()).toBeGreaterThanOrEqual(stands)
          }
          other.remove()
        })

        it.each(['focus', 'tap'])('does not jump as the field is used again with the page back, but not yet told of: %s', how => {
          const view = up(8, 4)
          turn(view, 678, 88)
          turn(view, 390, SHORT)
          act(() => view.field.blur())
          advance(60)
          view.relay(FULL)
          let stood = view.height()
          const steps = [() => how === 'tap' ? view.tap() : act(() => view.field.focus()), ...Array<() => void>(6).fill(frame)]
          for (const step of steps) {
            step()
            expect(Math.abs(view.height() - stood)).toBeLessThan(80)
            stood = view.height()
          }
        })

        it('holds the frame for every tap in a page the browser has zoomed', () => {
          viewport.width = 312
          vi.stubGlobal('screen', { width: 390, height: 900 })
          const view = shelved(8, 4)
          for (let i = 0; i < 2; i++) {
            view.tap()
            expect(view.app.style.height).toBe(`${FULL + BAR}px`)
            view.relay(SHORT)
            viewportHeight(SHORT + BAR)
            finishMotion()
            act(() => view.field.blur())
            view.relay(FULL)
            viewportHeight(FULL + BAR)
            finishMotion()
            advance(1500)
          }
        })

        it('is back at the end of the page once the keyboard is away with the field in use', () => {
          const view = up(8, 4)
          turn(view, 678, 88)
          turn(view, 390, FULL)
          expect([view.height(), view.app.style.height]).toEqual([FULL - 8, ''])
        })
      })

      it('goes there at once with reduced motion, and back to rest', () => {
        motion.reduced = true
        const view = shelved(8, 4)
        for (let i = 0; i < 2; i++) {
          view.tap()
          advance(LEAD + LAG)
          view.relay(SHORT)
          viewportHeight(SHORT + BAR)
          frame()
          expect(view.height()).toBe(SHORT + 8)
          act(() => view.field.blur())
          view.relay(FULL)
          viewportHeight(FULL + BAR)
          advance(1500)
          expect([view.height(), view.inner.style.height, view.app.style.height]).toEqual([FULL - 8, '', ''])
        }
        expect(motion.animations.filter(a => a.el === view.dock)).toHaveLength(0)
      })

      it.each([false, true])('stays inside the page on an Android phone (reduced=%s)', reduced => {
        vi.stubGlobal('CSS', { supports: () => false })
        motion.reduced = reduced
        const view = shelved(8, 4)
        act(() => view.field.focus())
        view.relay(SHORT)
        viewportHeight(SHORT + BAR)
        finishMotion()
        expect(view.height()).toBe(SHORT - 8)
        act(() => view.field.blur())
        view.relay(FULL)
        viewportHeight(FULL + BAR)
        finishMotion()
        expect(view.height()).toBe(FULL - 8)
      })

      it('goes there with no last keyboard to go by, and stays at rest with a hardware one', () => {
        localStorage.clear()
        const view = shelved(8, 4)
        view.tap()
        advance(LEAD + LAG)
        view.relay(SHORT)
        finishMotion()
        expect(view.height()).toBe(SHORT + 8)
        cleanup()
        document.body.replaceChildren()
        dvh = FULL + BAR
        const other = shelved(8, 4)
        other.tap()
        advance(1500)
        expect(other.height()).toBe(FULL - 8)
      })
    })

    it('goes straight to a keyboard that changes its height while it is up', () => {
      const view = phone(), draw = screen(view)
      view.tap()
      advance(LEAD + LAG)
      view.relay(SHORT)
      viewportHeight(SHORT + BAR)
      finishMotion()
      draw()
      view.relay(SHORT - 100)
      act(() => { viewport.height = SHORT - 100 + BAR; viewport.dispatchEvent(new Event('resize')) })
      const seen = Array.from({ length: 30 }, () => { draw(); return view.exact() })
      expect(Math.max(...seen)).toBeLessThanOrEqual(SHORT)
      expect(view.height()).toBe(SHORT - 100)
    })

    it('puts back a page that was scrolled only because the frame is taller than it', () => {
      const view = phone()
      const back = vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
      vi.stubGlobal('scrollY', 8)
      const scroll = () => act(() => { window.dispatchEvent(new Event('scroll')) })
      view.tap()
      scroll() // The phone can be making room for a keyboard it has not reported.
      expect(back).not.toHaveBeenCalled()
      view.relay(SHORT)
      scroll()
      expect(back).toHaveBeenCalledWith(0, 0)
    })

    describe('turned with the keyboard up', () => {
      const back = () => vi.spyOn(window, 'scrollTo').mockImplementation(() => { vi.stubGlobal('scrollY', 0); viewport.offsetTop = 0 })
      /** Each way up is laid out above its keyboard: `ways` turns after the first. */
      const turned = (ways: number) => {
        const view = phone()
        view.tap()
        view.relay(SHORT)
        viewportHeight(SHORT + BAR)
        finishMotion()
        for (let i = 0; i < ways; i++) {
          viewport.width = i % 2 ? 390 : 844
          view.relay(i % 2 ? SHORT : 78)
          viewportHeight((i % 2 ? SHORT : 78) + BAR)
          finishMotion()
        }
        return view
      }

      it.each([['page', 1], ['page', 6], ['view', 1], ['view', 6]])('puts back a %s that the phone moved, after %i turns', (what, ways) => {
        const undone = back()
        turned(ways)
        if (what === 'page') vi.stubGlobal('scrollY', 119)
        else viewport.offsetTop = 119
        act(() => { window.dispatchEvent(new Event('scroll')) })
        expect(undone).toHaveBeenCalledWith(0, 0)
      })

      it('puts it back with no event to tell of it', () => {
        const undone = back()
        turned(2)
        vi.stubGlobal('scrollY', 119)
        advance(300)
        expect(undone).toHaveBeenCalledWith(0, 0)
      })

      it('leaves a page alone that is pinched larger', () => {
        const undone = back()
        turned(2)
        viewport.scale = 2
        vi.stubGlobal('scrollY', 119)
        act(() => { window.dispatchEvent(new Event('scroll')) })
        advance(300)
        expect(undone).not.toHaveBeenCalled()
      })
    })

    it('does not touch the scroll of a phone whose keyboard lies over the page', () => {
      const undone = vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
      const view = phone()
      view.tap()
      viewportHeight(SHORT + BAR)
      viewport.width = 844
      viewportHeight(120)
      vi.stubGlobal('scrollY', 119)
      act(() => { window.dispatchEvent(new Event('scroll')) })
      advance(300)
      expect(undone).not.toHaveBeenCalled()
    })

    it('leaves the page to a field elsewhere in it', () => {
      const view = phone()
      view.tap()
      view.relay(SHORT)
      viewportHeight(SHORT + BAR)
      finishMotion()
      act(() => document.body.appendChild(document.createElement('input')).focus())
      frame()
      expect(view.app.style.height).toBe('')
    })

    it('never leaves the frame tall once nothing is typed into, whatever the page reports', () => {
      const view = phone()
      view.tap()
      view.relay(SHORT)
      viewportHeight(SHORT + BAR)
      finishMotion()
      act(() => view.field.blur())
      frame()
      finishMotion()
      advance(1100) // The page never gets its height back.
      expect([view.app.style.height, view.inner.style.height, coveredHeight(view.list)]).toEqual(['', '', 0])
      expect(vi.getTimerCount()).toBe(0)
    })

    it('goes down with the keyboard, before the page gets its height back', () => {
      const view = phone()
      view.tap()
      view.relay(SHORT)
      viewportHeight(SHORT + BAR)
      finishMotion()
      act(() => view.field.blur())
      frame()
      advance(180)
      expect(view.edge()).toBe(FULL)
      expect(view.height()).toBeGreaterThan(SHORT + 60)
      const slides = motion.animations.length
      view.relay(FULL)
      viewportHeight(FULL + BAR)
      expect(motion.animations).toHaveLength(slides)
      advance(400)
      expect([view.edge(), view.app.style.height, view.inner.style.height]).toEqual([FULL, '', ''])
      expect(vi.getTimerCount()).toBe(0)
    })

    it('lets go of the frame when no keyboard comes, and on unmount', () => {
      localStorage.clear()
      const view = phone()
      view.tap()
      expect(view.app.style.height).toBe(`${FULL + BAR}px`)
      act(() => vi.advanceTimersByTime(1100))
      expect(view.app.style.height).toBe('')
      view.relay(SHORT)
      view.unmount()
      expect(view.app.style.height).toBe('')
    })

    it('holds the frame no longer than that after a blur with no keyboard', () => {
      const view = phone()
      localStorage.clear()
      view.tap()
      advance(1100)
      act(() => view.field.blur())
      frame()
      advance(1100)
      expect(view.app.style.height).toBe('')
      expect(vi.getTimerCount()).toBe(0)
    })

    it('gives a new tap the whole wait for its keyboard', () => {
      localStorage.clear()
      const view = phone()
      view.tap()
      advance(1100)
      act(() => view.field.blur())
      frame()
      advance(500)
      act(() => view.field.focus())
      advance(400)
      view.relay(SHORT)
      expect(view.edge()).toBe(FULL)
    })

    it('still slides down when the keyboard leaves long after the focus did', () => {
      const view = phone()
      view.tap()
      view.relay(SHORT)
      viewportHeight(SHORT + BAR)
      finishMotion()
      const other = document.body.appendChild(document.createElement('input'))
      act(() => other.focus())
      frame()
      finishMotion()
      advance(3000)
      act(() => other.blur())
      view.relay(FULL)
      expect(view.height()).toBeLessThan(FULL - 100)
      advance(400)
      expect(view.height()).toBe(FULL)
    })

    /** The composer is used once, and then a field of another kind with the keyboard up. */
    function usedElsewhere(kind: string) {
      const view = phone()
      const other = document.body.appendChild(document.createElement(kind))
      const size = (height: number) => { view.relay(height); viewportHeight(height + BAR); finishMotion(); advance(1500) }
      view.tap()
      size(SHORT)
      act(() => view.field.blur())
      size(FULL)
      act(() => other.focus())
      size(SHORT)
      return { ...view, other }
    }

    it.each(['input', 'iframe'])('does not slide as a notice comes over the chat while an %s has the keyboard', kind => {
      const view = usedElsewhere(kind)
      const slides = motion.animations.length
      for (const notice of [90, 0]) {
        const box = () => DOMRect.fromRect({ y: BAR + notice, height: SHORT - notice, width: 390 })
        vi.spyOn(view.outer, 'getBoundingClientRect').mockImplementation(box)
        vi.spyOn(view.inner, 'getBoundingClientRect').mockImplementation(box)
        view.relay(SHORT)
        frame()
      }
      expect(motion.animations).toHaveLength(slides)
    })

    it('slides back up when the composer is left for a field in a frame of its own with the keyboard up', () => {
      const view = phone()
      const other = document.body.appendChild(document.createElement('iframe'))
      view.tap()
      view.relay(SHORT)
      viewportHeight(SHORT + BAR)
      finishMotion()
      act(() => other.focus())
      frame()
      finishMotion()
      advance(3000)
      const slides = motion.animations.length
      view.relay(SHORT)
      frame()
      expect(motion.animations.length).toBeGreaterThan(slides)
    })
  })

  it('slides down for the keyboard of another field on a page with no app frame', () => {
    let page = 659
    const append = document.body.append.bind(document.body)
    vi.spyOn(document.body, 'append').mockImplementation((...nodes) => {
      const node = nodes[0] as HTMLElement
      if (node.style?.visibility === 'hidden') vi.spyOn(node, 'getBoundingClientRect').mockImplementation(() => DOMRect.fromRect({ height: page }))
      append(...nodes)
    })
    const view = mount()
    const size = (height: number) => { page = height; view.resize(height - 42); viewportHeight(height); finishMotion() }
    size(394)
    act(() => view.field.blur())
    size(659)
    const other = document.body.appendChild(document.createElement('input'))
    act(() => other.focus())
    size(394)
    act(() => other.blur())
    const slides = motion.animations.length
    page = 659
    view.resize(617)
    expect(motion.animations.length).toBeGreaterThan(slides)
  })

  it('follows native small steps without a second animation', () => {
    const view = mount()
    for (const height of [630, 600, 570, 540, 510, 480, 450, 420, 394]) {
      viewportHeight(height)
      expect(view.inner.style.height).toBe(`${height - 42}px`)
    }
    expect(motion.animations).toHaveLength(0)
  })

  it('applies reduced motion immediately while retaining a shared viewport', () => {
    motion.reduced = true
    const view = mount()
    viewportHeight(394)
    expect(view.inner.style.height).toBe('352px')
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
    expect(view.inner.style.height).toBe('517px')
    viewport.scale = 2
    viewport.width = 195
    viewportHeight(200)
    expect(view.inner.style.height).toBe('')
    viewport.scale = 1
    viewport.width = 390
    viewport.offsetTop = 0
    viewportHeight(394)
    expect(view.inner.style.height).toBe('352px')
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
      expect(view.inner.style.height).toBe('517px')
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
        expect(view.height()).toBe(352)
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
    it(`starts closing at blur, before the keyboard resizes (focus button=${focusButton})`, () => {
      const view = mount()
      viewportHeight(394)
      finishMotion()
      expect(view.height()).toBe(352)
      if (focusButton) {
        const button = document.createElement('button')
        view.inner.append(button)
        act(() => button.focus())
      } else {
        act(() => view.field.blur())
      }
      frame()
      expect(view.height()).toBe(352)
      advance(50)
      expect(view.height()).toBeGreaterThan(400)
      viewportHeight(659)
      finishMotion()
      expect(view.height()).toBe(617)
    })
  }

  it('keeps the pane above the keyboard when only its width changes, then releases it on close', () => {
    motion.reduced = true
    const view = mount()
    viewportHeight(394)
    view.resize(352)
    for (const width of [300, 390]) {
      view.resize(352, width)
      expect(view.inner.style.height).toBe('352px')
    }
    act(() => view.field.blur())
    viewportHeight(659)
    expect(view.inner.style.height).toBe('')
    expect(view.height()).toBe(352)
    view.resize(617)
    expect(view.height()).toBe(617)
  })

  it('fills the page when the device rotates before the first focus', () => {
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
    expect(opening.cancel).toHaveBeenCalled()
    expect(view.inner.style.height).toBe('352px')
    view.unmount()
    expect(view.inner.style.height).toBe('')
    expect(LayoutObserver.instances.every(observer => observer.targets.size === 0)).toBe(true)
  })
})
