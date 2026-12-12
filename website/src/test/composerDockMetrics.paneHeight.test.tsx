import { describe, it, expect, vi, afterEach } from 'vitest'
import { useRef } from 'react'
import { act, render, screen } from '@testing-library/react'
import { CHAT_DOCK_REST_VAR, CHAT_PANE_HEIGHT_VAR, DOCK_CARD_ATTR, DOCK_CARD_CAP_H, DOCK_CARD_MAX_H, useComposerDockMetrics } from '../pages/chat/composerDockMetrics'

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
  const { dockRef } = useComposerDockMetrics(scrollerRef)
  return (
    <>
      <div ref={scrollerRef} data-testid="scroller" />
      <div ref={dockRef} data-testid="dock">
        {card && <div {...{ [DOCK_CARD_ATTR]: '' }} data-testid="card" />}
      </div>
    </>
  )
}

const setHeight = (testId: string, prop: 'clientHeight' | 'offsetHeight', px: number) =>
  Object.defineProperty(screen.getByTestId(testId), prop, { configurable: true, value: px })
const mount = (card: boolean) => {
  vi.stubGlobal('ResizeObserver', HandFiredResizeObserver)
  vi.stubGlobal('requestAnimationFrame', (cb: () => void) => frames.push(cb))
  vi.stubGlobal('cancelAnimationFrame', (id: number) => { frames[id - 1] = () => {} })
  render(<Host card={card} />)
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

  it('caps a card at half the window or at what the pane has left, whichever is smaller, never at nothing', () => {
    // A floor above zero, then the smaller of half the small viewport and the pane's
    // remainder, which reads both variables the hook publishes, each with a fallback.
    expect(DOCK_CARD_MAX_H).toMatch(new RegExp(`^max-h-\\[max\\([1-9]\\d*rem,min\\(50svh,calc\\(var\\(${CHAT_PANE_HEIGHT_VAR},100svh\\)_-_var\\(${CHAT_DOCK_REST_VAR},\\d+rem\\)_-_\\d+rem\\)\\)\\)\\]$`))
  })

  it('writes the cap as a height too, the same length the limit sets', () => {
    expect(DOCK_CARD_CAP_H).toBe(DOCK_CARD_MAX_H.replace(/^max-h-/, 'h-'))
  })
})
