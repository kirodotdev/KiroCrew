import { describe, it, expect, vi, afterEach } from 'vitest'
import { useRef } from 'react'
import { act, render, screen } from '@testing-library/react'
import { CHAT_DOCK_REST_VAR, CHAT_PANE_HEIGHT_VAR, COMPOSER_INPUT_ATTR, DOCK_CARD_ATTR, DOCK_CARD_MAX_H, INPUT_ROOM_RESERVE_PX, useComposerDockMetrics } from '../pages/chat/composerDockMetrics'
import { CHAT_DOCK_INPUT_ROOM_VAR } from '../components/chat-input/sizing'

// happy-dom lays nothing out, so the observer's delivery and the frame after
// it are fired by hand and each height is set on its node.
let deliver: () => void = () => {}
let frames: Array<() => void> = []
let observed: Element[] = []
class HandFiredResizeObserver {
  constructor(callback: () => void) { deliver = callback }
  observe(target: Element): void { observed.push(target) }
  unobserve(target: Element): void { observed = observed.filter(el => el !== target) }
  disconnect(): void { observed = [] }
}

function Host({ card, editor = false }: { card: boolean; editor?: boolean }) {
  const scrollerRef = useRef<HTMLDivElement>(null)
  const { dockRef, dockH, dockGutter } = useComposerDockMetrics(scrollerRef)
  return (
    <>
      <div ref={scrollerRef} data-testid="scroller" style={{ paddingBottom: dockH }} />
      <div ref={dockRef} data-testid="dock" style={{ right: dockGutter }}>
        {card && <div {...{ [DOCK_CARD_ATTR]: '' }} data-testid="card" />}
        {editor && <div {...{ [COMPOSER_INPUT_ATTR]: '' }} data-testid="editor" />}
      </div>
    </>
  )
}

const setHeight = (testId: string, prop: 'clientHeight' | 'offsetHeight', px: number) =>
  Object.defineProperty(screen.getByTestId(testId), prop, { configurable: true, value: px })
const size = (testId: string, sizes: Partial<Record<'clientWidth' | 'offsetWidth' | 'clientHeight' | 'offsetHeight', number>>) => {
  for (const [prop, value] of Object.entries(sizes)) Object.defineProperty(screen.getByTestId(testId), prop, { configurable: true, value })
}
const mount = (card: boolean, editor = false) => {
  vi.stubGlobal('ResizeObserver', HandFiredResizeObserver)
  vi.stubGlobal('requestAnimationFrame', (cb: () => void) => frames.push(cb))
  vi.stubGlobal('cancelAnimationFrame', (id: number) => { frames[id - 1] = () => {} })
  render(<Host card={card} editor={editor} />)
  // On screen: a dock without a width is a hidden one.
  size('dock', { clientWidth: 800 })
}
const nextFrame = () => { for (const cb of frames.splice(0)) cb() }
const measure = () => { act(() => deliver()); nextFrame() }
const dockVar = (name: string) => screen.getByTestId('dock').style.getPropertyValue(name)

afterEach(() => {
  vi.unstubAllGlobals()
  observed = []
  frames = []
})

describe('useComposerDockMetrics pane and dock variables', () => {
  it('publishes the pane height: the smaller of the scroller and the box the dock floats in, which it does not watch', () => {
    mount(false)
    setHeight('scroller', 'clientHeight', 360)
    measure()
    expect(dockVar(CHAT_PANE_HEIGHT_VAR)).toBe('360px')
    const pane = document.createElement('div')
    Object.defineProperty(pane, 'clientHeight', { configurable: true, value: 240 })
    Object.defineProperty(screen.getByTestId('dock'), 'offsetParent', { configurable: true, value: pane })
    // A dock taller than the pane pads the scroller's own box past the pane.
    setHeight('scroller', 'clientHeight', 428)
    measure()
    expect(dockVar(CHAT_PANE_HEIGHT_VAR)).toBe('240px')
    // An ancestor observed from inside a delivery makes the browser report a resize-loop error.
    expect(observed).not.toContain(pane)
  })

  it('publishes no pane height while no box has one, so the cap falls back instead of collapsing', () => {
    mount(false)
    setHeight('scroller', 'clientHeight', 360)
    measure()
    setHeight('scroller', 'clientHeight', 0)
    measure()
    expect(dockVar(CHAT_PANE_HEIGHT_VAR)).toBe('')
  })

  it('publishes what the dock holds besides its card, follows the composer growing, and watches the card', () => {
    mount(true)
    setHeight('dock', 'offsetHeight', 420)
    setHeight('card', 'offsetHeight', 240)
    measure()
    expect(dockVar(CHAT_DOCK_REST_VAR)).toBe('180px')
    // A card that changes height while the dock keeps its own is still measured.
    expect(observed).toContain(screen.getByTestId('card'))
    setHeight('dock', 'offsetHeight', 500)
    measure()
    expect(dockVar(CHAT_DOCK_REST_VAR)).toBe('260px')
  })

  it('writes the variables on the next frame, never inside the delivery that measured them', () => {
    mount(false)
    setHeight('scroller', 'clientHeight', 360)
    // A write inside the delivery resizes what the observer watches, which the browser reports as a resize-loop error.
    act(() => deliver())
    expect(dockVar(CHAT_PANE_HEIGHT_VAR)).toBe('')
    nextFrame()
    expect(dockVar(CHAT_PANE_HEIGHT_VAR)).toBe('360px')
    // An unchanged measurement asks for no frame.
    act(() => deliver())
    expect(frames).toHaveLength(0)
  })

  it('counts the whole dock as the rest while it holds no card', () => {
    mount(false)
    setHeight('dock', 'offsetHeight', 90)
    measure()
    expect(dockVar(CHAT_DOCK_REST_VAR)).toBe('90px')
  })

  it('keeps every size while the page is hidden: the strip, the scrollbar inset and what caps a card', () => {
    mount(true)
    const shown = () => [
      screen.getByTestId('scroller').style.paddingBottom, screen.getByTestId('dock').style.right, dockVar(CHAT_PANE_HEIGHT_VAR), dockVar(CHAT_DOCK_REST_VAR),
    ]
    size('scroller', { clientWidth: 800, offsetWidth: 806, clientHeight: 360, offsetHeight: 360 })
    size('dock', { offsetHeight: 240 })
    size('card', { offsetHeight: 150 })
    measure()
    expect(shown()).toEqual(['240px', '6px', '360px', '90px'])
    // A `display: none` around the page leaves none of them a box, and the observer says so.
    size('scroller', { clientWidth: 0, offsetWidth: 0, clientHeight: 0, offsetHeight: 0 })
    size('dock', { clientWidth: 0, offsetHeight: 0 })
    size('card', { offsetHeight: 0 })
    measure()
    expect(shown()).toEqual(['240px', '6px', '360px', '90px'])
    // On screen, a dock that holds nothing covers nothing.
    size('scroller', { clientWidth: 800, offsetWidth: 800, clientHeight: 360, offsetHeight: 360 })
    size('dock', { clientWidth: 800, offsetHeight: 0 })
    measure()
    expect(shown().slice(0, 2)).toEqual(['0px', '0px'])
  })

  it('caps a card at half the window or at what the pane has left, whichever is smaller, never at nothing', () => {
    // A floor above zero, then the smaller of half the small viewport and the pane's
    // remainder, which reads both variables the hook publishes, each with a fallback.
    expect(DOCK_CARD_MAX_H).toMatch(new RegExp(`^max-h-\\[max\\([1-9]\\d*rem,min\\(50svh,calc\\(var\\(${CHAT_PANE_HEIGHT_VAR},100svh\\)_-_var\\(${CHAT_DOCK_REST_VAR},\\d+rem\\)_-_\\d+rem\\)\\)\\)\\]$`))
  })

  describe("the editor's room", () => {
    it('is the pane less the rest of the dock and the reserve, so a draft in a short pane scrolls inside the editor', () => {
      // The short split pane of the report: 203px, and a dock 232px tall around a 140px editor.
      mount(false, true)
      setHeight('scroller', 'clientHeight', 203)
      setHeight('dock', 'offsetHeight', 232)
      setHeight('editor', 'offsetHeight', 140)
      measure()
      expect(dockVar(CHAT_DOCK_INPUT_ROOM_VAR)).toBe(`${203 - 92 - INPUT_ROOM_RESERVE_PX}px`)
    })

    it('settles once the editor takes its room, because the rest of the dock does not change', () => {
      mount(false, true)
      setHeight('scroller', 'clientHeight', 203)
      setHeight('dock', 'offsetHeight', 232)
      setHeight('editor', 'offsetHeight', 140)
      measure()
      setHeight('dock', 'offsetHeight', 92 + 47)
      setHeight('editor', 'offsetHeight', 47)
      measure()
      expect(dockVar(CHAT_DOCK_INPUT_ROOM_VAR)).toBe('47px')
      // The next delivery reads the same sizes and asks for no frame.
      act(() => deliver())
      expect(frames).toHaveLength(0)
    })

    it("leaves the card out, because the card's own cap reads the editor's height", () => {
      mount(true, true)
      setHeight('scroller', 'clientHeight', 300)
      setHeight('dock', 'offsetHeight', 420)
      setHeight('card', 'offsetHeight', 240)
      setHeight('editor', 'offsetHeight', 100)
      measure()
      expect(dockVar(CHAT_DOCK_INPUT_ROOM_VAR)).toBe(`${300 - 80 - INPUT_ROOM_RESERVE_PX}px`)
      // The card shrinks to its cap: the editor's room stays where it was.
      setHeight('dock', 'offsetHeight', 276)
      setHeight('card', 'offsetHeight', 96)
      measure()
      expect(dockVar(CHAT_DOCK_INPUT_ROOM_VAR)).toBe(`${300 - 80 - INPUT_ROOM_RESERVE_PX}px`)
    })

    it('is never below zero, and the editor keeps its own floor', () => {
      mount(false, true)
      setHeight('scroller', 'clientHeight', 120)
      setHeight('dock', 'offsetHeight', 200)
      setHeight('editor', 'offsetHeight', 44)
      measure()
      expect(dockVar(CHAT_DOCK_INPUT_ROOM_VAR)).toBe('0px')
    })

    it('is not set while no box has a height or the dock holds no editor, so the cap stays half the window', () => {
      mount(false, true)
      setHeight('scroller', 'clientHeight', 203)
      setHeight('dock', 'offsetHeight', 232)
      setHeight('editor', 'offsetHeight', 140)
      measure()
      setHeight('scroller', 'clientHeight', 0)
      measure()
      expect(dockVar(CHAT_DOCK_INPUT_ROOM_VAR)).toBe('')
    })

    it('is not set on a dock with no editor', () => {
      mount(false)
      setHeight('scroller', 'clientHeight', 203)
      setHeight('dock', 'offsetHeight', 90)
      measure()
      expect(dockVar(CHAT_DOCK_INPUT_ROOM_VAR)).toBe('')
    })
  })

})
