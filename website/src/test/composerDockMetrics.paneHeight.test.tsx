import { describe, it, expect, vi, afterEach } from 'vitest'
import { useRef } from 'react'
import { act, render, screen } from '@testing-library/react'
import { CHAT_DOCK_FLOOR_VAR, CHAT_DOCK_REST_VAR, CHAT_PANE_HEIGHT_VAR, DOCK_CARD_ATTR, DOCK_CARD_MAX_H, DOCK_CLEARANCE_PX, DOCK_PRECARDS_ATTR, TOP_DOWN_DOCK_MIN_H, TOP_DOWN_TRANSCRIPT_RESERVE_PX, topDownDockMaxHeight, useComposerDockMetrics } from '../pages/chat/composerDockMetrics'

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

function Host({ card }: { card: boolean }) {
  const scrollerRef = useRef<HTMLDivElement>(null)
  const { dockRef, dockH, dockGutter } = useComposerDockMetrics(scrollerRef)
  return (
    <>
      <div ref={scrollerRef} data-testid="scroller" style={{ paddingBottom: dockH }} />
      <div ref={dockRef} data-testid="dock" style={{ right: dockGutter }}>
        {card && <div {...{ [DOCK_CARD_ATTR]: '' }} data-testid="card" />}
      </div>
    </>
  )
}

const setHeight = (testId: string, prop: 'clientHeight' | 'offsetHeight', px: number) =>
  Object.defineProperty(screen.getByTestId(testId), prop, { configurable: true, value: px })
const size = (testId: string, sizes: Partial<Record<'clientWidth' | 'offsetWidth' | 'clientHeight' | 'offsetHeight', number>>) => {
  for (const [prop, value] of Object.entries(sizes)) Object.defineProperty(screen.getByTestId(testId), prop, { configurable: true, value })
}
// A top-down host: the input area holds the cards box that shrinks at the cap,
// a crew chip row and the composer row, which do not.
function TopDownHost({ topDown }: { topDown: boolean }) {
  const scrollerRef = useRef<HTMLDivElement>(null)
  const { dockRef, inputAreaRef } = useComposerDockMetrics(scrollerRef, topDown)
  return (
    <>
      <div ref={scrollerRef} data-testid="scroller" />
      <div ref={dockRef} data-testid="dock">
        <div ref={inputAreaRef}>
          <div data-testid="chip" />
          <div data-testid="precards" {...(topDown ? { [DOCK_PRECARDS_ATTR]: '' } : null)} />
          <div data-testid="row" />
        </div>
      </div>
    </>
  )
}
const mountTopDown = (topDown: boolean) => {
  vi.stubGlobal('ResizeObserver', HandFiredResizeObserver)
  vi.stubGlobal('requestAnimationFrame', (cb: () => void) => frames.push(cb))
  vi.stubGlobal('cancelAnimationFrame', (id: number) => { frames[id - 1] = () => {} })
  render(<TopDownHost topDown={topDown} />)
  // On screen: a dock without a width is a hidden one.
  size('dock', { clientWidth: 800 })
}
const mount = (card: boolean) => {
  vi.stubGlobal('ResizeObserver', HandFiredResizeObserver)
  vi.stubGlobal('requestAnimationFrame', (cb: () => void) => frames.push(cb))
  vi.stubGlobal('cancelAnimationFrame', (id: number) => { frames[id - 1] = () => {} })
  render(<Host card={card} />)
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

  // An expanded queue in a short top-down pane once filled the whole height
  // under the dock's top, leaving no transcript row and pushing the jump pill
  // out of the pane (PR #54098 review).
  it('caps the top-down dock short of the pane bottom by the transcript and jump pill reserve', () => {
    // The scroller's clearance, the 40px jump pill and at least 4rem of rows.
    expect(TOP_DOWN_TRANSCRIPT_RESERVE_PX).toBeGreaterThanOrEqual(DOCK_CLEARANCE_PX + 40 + 64)
    expect(topDownDockMaxHeight(89)).toBe(`calc(100% - ${89 + TOP_DOWN_TRANSCRIPT_RESERVE_PX}px)`)
    // The floor that keeps the composer inside the measured dock is the dock's
    // min-height, which wins over the cap; it reads the variable the hook publishes.
    expect(TOP_DOWN_DOCK_MIN_H).toBe(`var(${CHAT_DOCK_FLOOR_VAR})`)
  })

  // At the cap the composer row keeps its height while the dock does not, so a
  // cap under the row let the row spill past `dockH` (PR #54098 review, round 2).
  it('top-down: publishes the input area minus the shrinking cards box as the floor, and follows a growing row', () => {
    mountTopDown(true)
    setHeight('precards', 'offsetHeight', 300)
    setHeight('chip', 'offsetHeight', 24)
    setHeight('row', 'offsetHeight', 200)
    measure()
    expect(dockVar(CHAT_DOCK_FLOOR_VAR)).toBe('224px')
    // The rows are watched: at the cap a growing composer resizes only itself.
    expect(observed).toEqual(expect.arrayContaining([screen.getByTestId('row'), screen.getByTestId('chip')]))
    expect(observed).not.toContain(screen.getByTestId('precards'))
    setHeight('row', 'offsetHeight', 140)
    measure()
    expect(dockVar(CHAT_DOCK_FLOOR_VAR)).toBe('164px')
  })

  it('bottom layout: publishes no floor and watches no input-area row', () => {
    mountTopDown(false)
    setHeight('row', 'offsetHeight', 200)
    measure()
    expect(dockVar(CHAT_DOCK_FLOOR_VAR)).toBe('')
    expect(observed).not.toContain(screen.getByTestId('row'))
  })

  // The top-down layout puts the dock first (ComposerFocusOrder), so the
  // dock's ref runs before the scroller's and finds no scroller to watch.
  it('watches a scroller that mounts after the dock from the first measurement', () => {
    function DockFirstHost() {
      const scrollerRef = useRef<HTMLDivElement>(null)
      const { dockRef } = useComposerDockMetrics(scrollerRef, true)
      return (
        <>
          <div ref={dockRef} data-testid="dock" />
          <div ref={scrollerRef} data-testid="scroller" />
        </>
      )
    }
    vi.stubGlobal('ResizeObserver', HandFiredResizeObserver)
    vi.stubGlobal('requestAnimationFrame', (cb: () => void) => frames.push(cb))
    vi.stubGlobal('cancelAnimationFrame', (id: number) => { frames[id - 1] = () => {} })
    render(<DockFirstHost />)
    size('dock', { clientWidth: 800 })
    expect(observed).not.toContain(screen.getByTestId('scroller'))

    act(() => deliver())
    // Not from inside the delivery: the scroller is not deeper than the dock,
    // so a browser would skip it and report a resize-loop error.
    expect(observed).not.toContain(screen.getByTestId('scroller'))
    nextFrame()

    expect(observed).toContain(screen.getByTestId('scroller'))
  })

})
